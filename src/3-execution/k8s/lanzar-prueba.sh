#!/bin/sh
# Launches a load test (JMeter Job) and shows its output live.
# Usage, from src/3-execution/k8s:  ./lanzar-prueba.sh [scenario] [app|storm] [--workers N]
#   scenario: humo (smoke, default), normal, pico (peak) or estres (stress) (escenarios/*.properties)
#   target:   app     test app with its own plan (default)
#             storm   the target app (./desplegar-objetivo.sh) with the 2-processing plan
#                     (./cargar-plan.sh); JMeter receives host=objetivo and the app's port
#   --workers N  distributed test: Kubernetes starts N JMeter workers (jmeter-workers.yaml),
#                the load is split among them and they are shut down again at the end.
#                Without the option, a single JMeter pod generates all the load (as always).
set -e
cd "$(dirname "$0")"
# In Git Bash (Windows) stops paths like pod:/resultados from being converted to Windows paths
export MSYS_NO_PATHCONV=1
NS=lab-jmeter

# Arguments: scenario and target by position; --workers N anywhere
NUM_WORKERS=0
POSICIONALES=""
while [ $# -gt 0 ]; do
  case "$1" in
    --workers)   NUM_WORKERS="${2:?Usage: --workers N}"; shift 2 ;;
    --workers=*) NUM_WORKERS="${1#--workers=}"; shift ;;
    *)           POSICIONALES="$POSICIONALES $1"; shift ;;
  esac
done
set -- $POSICIONALES
ESCENARIO="${1:-humo}"
OBJETIVO="${2:-app}"
case "$NUM_WORKERS" in
  ''|*[!0-9]*) echo "--workers needs a number (0 = no workers)"; exit 1 ;;
esac

if [ ! -f "escenarios/$ESCENARIO.properties" ]; then
  echo "Scenario '$ESCENARIO' does not exist. Available:"
  ls escenarios | sed 's/\.properties$//; s/^/  /'
  exit 1
fi

# Plan (ConfigMap), app JMeter points to and pass criteria for each target
case "$OBJETIVO" in
  app)     PLAN=jmeter-plan;         HOST=app;      CRITERIOS=app ;;
  storm)   PLAN=jmeter-plan-storm;   HOST=objetivo; CRITERIOS=objetivo
           if ! kubectl -n "$NS" get configmap jmeter-plan-storm >/dev/null 2>&1; then
             echo "No plan loaded yet: run ./cargar-plan.sh <file.jmx>"
             exit 1
           fi ;;
  *)       echo "Unknown target '$OBJETIVO': use app or storm"; exit 1 ;;
esac
if [ "$HOST" = objetivo ] && ! kubectl -n "$NS" get deploy objetivo >/dev/null 2>&1; then
  echo "No target app deployed: ./desplegar-objetivo.sh --imagen <image> | --jar <file.jar>"
  exit 1
fi
# Port the app listens on (its Service's); the plan receives it as ${__P(port)}
PUERTO=$(kubectl -n "$NS" get svc "$HOST" -o jsonpath='{.spec.ports[0].port}')

# Pass criteria (MAX_ERRORES_PCT and MAX_P95_MS)
. "criterios/$CRITERIOS.properties"

# Each test saves its results in its own folder
ID="$ESCENARIO-$OBJETIVO-$(date +%Y%m%d-%H%M%S)"

# Distributed test: N workers are requested from Kubernetes and we wait until they are ready
WORKERS=""
if [ "$NUM_WORKERS" -gt 0 ]; then
  if ! kubectl -n "$NS" get deploy jmeter-worker >/dev/null 2>&1; then
    echo "The workers are not deployed: ./desplegar.sh (or kubectl apply -f jmeter-workers.yaml)"
    exit 1
  fi
  # It makes no sense to have more workers than users (each worker gets at least one)
  VUSERS=$(sed -n 's/^vusers=//p' "escenarios/$ESCENARIO.properties" | tr -d '\r ')
  if [ -n "$VUSERS" ] && [ "$NUM_WORKERS" -gt "$VUSERS" ]; then
    echo "Scenario '$ESCENARIO' has $VUSERS users: using $VUSERS workers instead of $NUM_WORKERS."
    NUM_WORKERS=$VUSERS
  fi
  ID="$ESCENARIO-$OBJETIVO-${NUM_WORKERS}workers-$(date +%Y%m%d-%H%M%S)"
  echo "Starting $NUM_WORKERS JMeter workers..."
  kubectl -n "$NS" scale deploy jmeter-worker --replicas="$NUM_WORKERS" >/dev/null
  kubectl -n "$NS" rollout status deploy jmeter-worker --timeout=180s >/dev/null
  # IPs of the ready workers, from the jmeter-worker Service (excludes those shutting down)
  for i in $(seq 1 30); do
    WORKERS=$(kubectl -n "$NS" get endpointslices -l kubernetes.io/service-name=jmeter-worker \
      -o jsonpath='{range .items[*].endpoints[?(@.conditions.ready==true)]}{.addresses[0]}{"\n"}{end}' | sort -u | paste -sd, -)
    [ "$(echo "$WORKERS" | tr ',' '\n' | grep -c .)" -eq "$NUM_WORKERS" ] && break
    sleep 2
  done
  echo "Workers ready: $WORKERS"
fi

# The master uses the same image as the workers: the local one (lab-jmeter) or the registry one if
# the lab was deployed with REGISTRO=... ./desplegar.sh
IMAGEN=$(kubectl -n "$NS" get deploy jmeter-worker -o jsonpath='{.spec.template.spec.containers[0].image}' 2>/dev/null || true)
POLITICA=$(kubectl -n "$NS" get deploy jmeter-worker -o jsonpath='{.spec.template.spec.containers[0].imagePullPolicy}' 2>/dev/null || true)

# A Job cannot be run again: the previous one is deleted and a new one is created
kubectl -n "$NS" delete job jmeter --ignore-not-found
sed -e "s/__ESCENARIO__/$ESCENARIO/g" -e "s/__PLAN__/$PLAN/g" -e "s/__HOST__/$HOST/g" -e "s/__ID__/$ID/g" \
    -e "s/__PUERTO__/$PUERTO/g" \
    -e "s/__WORKERS__/$WORKERS/g" \
    -e "s|image: lab-jmeter:latest|image: ${IMAGEN:-lab-jmeter:latest}|" \
    -e "s|imagePullPolicy: Never|imagePullPolicy: ${POLITICA:-Never}|" \
    -e "s/__MAX_ERRORES_PCT__/$MAX_ERRORES_PCT/g" -e "s/__MAX_P95_MS__/$MAX_P95_MS/g" jmeter-job.yaml | kubectl apply -f -

echo "Scenario '$ESCENARIO' against $OBJETIVO running:"
grep -v '^#' "escenarios/$ESCENARIO.properties" | grep . | sed 's/^/  /'
echo "Dashboard: http://localhost:30000/d/lab-jmeter-k8s"
kubectl -n "$NS" wait --for=condition=ready pod -l job-name=jmeter --timeout=120s >/dev/null 2>&1 || true
# If the test is stopped by force (the Job is deleted) the logs are cut off with an error:
# we carry on anyway to copy whatever there was time to save
kubectl -n "$NS" logs -f job/jmeter || true

# logs -f ends when the pod ends; we wait for the Job to reach its final state
for i in $(seq 1 30); do
    ESTADO=$(kubectl -n "$NS" get job jmeter -o jsonpath='{.status.succeeded}/{.status.failed}' 2>/dev/null || echo borrado)
  [ "$ESTADO" != "/" ] && break
  sleep 1
done

# Workers are only needed during the test: they are scaled back to 0 to free memory
if [ "$NUM_WORKERS" -gt 0 ]; then
  kubectl -n "$NS" scale deploy jmeter-worker --replicas=0 >/dev/null
  echo "Workers stopped."
fi

# Copies the results from the cluster's disk to this machine (from the helper pod "resultados")
mkdir -p resultados
POD=$(kubectl -n "$NS" get pod -l app=resultados -o jsonpath='{.items[0].metadata.name}')
if kubectl -n "$NS" cp "$POD:/resultados/$ID" "resultados/$ID" >/dev/null 2>&1; then
  echo "Results saved in k8s/resultados/$ID (report: informe/index.html)"
else
  echo "Could not copy the results (they are still on the cluster's jmeter-resultados volume)"
fi

# Test stopped early (by hand, with the red button or by an alert):
# whoever stops it leaves abortada.txt and the verdict does not count
if [ -f "resultados/$ID/abortada.txt" ]; then
  echo "Test '$ESCENARIO' against $OBJETIVO: ABORTED (stopped: $(cat "resultados/$ID/abortada.txt"))."
  [ "$ESTADO" = borrado ] && echo "No HTML report: it can be generated from the .jtl (jmeter -g resultados.jtl -o informe)."
  exit 3
fi

case "$ESTADO" in
  1/*) echo "Test '$ESCENARIO' against $OBJETIVO: PASSED." ;;
  */1) echo "Test '$ESCENARIO' against $OBJETIVO: FAILED (details above)."; exit 1 ;;
  *)   echo "Could not determine the result. Check: kubectl -n $NS describe job jmeter"; exit 2 ;;
esac
