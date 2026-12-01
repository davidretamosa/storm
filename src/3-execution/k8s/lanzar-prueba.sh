
#!/bin/sh

set -e

cd "$(dirname "$0")"

export MSYS_NO_PATHCONV=1

NS=lab-jmeter
NUM_WORKERS=0
LOAD_MODE=ramp
POSICIONALES=""

while [ $# -gt 0 ]; do
  case "$1" in
    --workers)
      NUM_WORKERS="${2:?Usage: --workers N}"
      shift 2
      ;;
    --workers=*)
      NUM_WORKERS="${1#--workers=}"
      shift
      ;;
    --mode)
      LOAD_MODE="${2:?Usage: --mode ramp|steps}"
      shift 2
      ;;
    --mode=*)
      LOAD_MODE="${1#--mode=}"
      shift
      ;;
    *)
      POSICIONALES="$POSICIONALES $1"
      shift
      ;;
  esac
done

set -- $POSICIONALES

case "$LOAD_MODE" in
  ramp|steps)
    ;;
  *)
    echo "Invalid load mode: $LOAD_MODE"
    exit 1
    ;;
esac

ESCENARIO="${1:-humo}"
OBJETIVO="${2:-app}"

case "$NUM_WORKERS" in
  ''|*[!0-9]*)
    echo "--workers requires a non-negative integer"
    exit 1
    ;;
esac

if [ "$LOAD_MODE" = "ramp" ]; then

  if [ ! -f "escenarios/$ESCENARIO.properties" ]; then
    echo "Unknown ramp scenario: $ESCENARIO"
    exit 1
  fi

else

  case "$ESCENARIO" in
    gentle|standard|fast|custom)
      ;;
    *)
      echo "Unknown step profile: $ESCENARIO"
      exit 1
      ;;
  esac

  if [ "$NUM_WORKERS" -gt 0 ]; then
    echo "Distributed workers are not supported for Step Load."
    exit 1
  fi

fi

case "$OBJETIVO" in
  app)
    PLAN=jmeter-plan
    HOST=app
    CRITERIOS=app
    ;;

  storm)
    PLAN=jmeter-plan-storm
    HOST=objetivo
    CRITERIOS=objetivo

    if ! kubectl -n "$NS" get configmap jmeter-plan-storm >/dev/null 2>&1; then
      echo "No STORM JMeter plan loaded."
      exit 1
    fi
    ;;

  *)
    echo "Unknown target: $OBJETIVO"
    exit 1
    ;;
esac

if [ "$HOST" = objetivo ]; then
  if ! kubectl -n "$NS" get deploy objetivo >/dev/null 2>&1; then
    echo "Target application is not deployed."
    exit 1
  fi
fi

PUERTO=$(
  kubectl -n "$NS" get svc "$HOST" \
    -o jsonpath='{.spec.ports[0].port}'
)

. "criterios/$CRITERIOS.properties"

ID="$ESCENARIO-$OBJETIVO-$(date +%Y%m%d-%H%M%S)"

WORKERS=""

if [ "$NUM_WORKERS" -gt 0 ]; then

  if ! kubectl -n "$NS" get deploy jmeter-worker >/dev/null 2>&1; then
    echo "JMeter workers are not deployed."
    exit 1
  fi

  VUSERS=$(
    sed -n 's/^vusers=//p' \
      "escenarios/$ESCENARIO.properties" |
    tr -d '\r '
  )

  if [ -n "$VUSERS" ] && [ "$NUM_WORKERS" -gt "$VUSERS" ]; then
    NUM_WORKERS=$VUSERS
  fi

  ID="$ESCENARIO-$OBJETIVO-${NUM_WORKERS}workers-$(date +%Y%m%d-%H%M%S)"

  echo "Starting $NUM_WORKERS JMeter workers..."

  kubectl -n "$NS" scale deploy jmeter-worker \
    --replicas="$NUM_WORKERS" >/dev/null

  kubectl -n "$NS" rollout status deploy jmeter-worker \
    --timeout=180s >/dev/null

  for i in $(seq 1 30); do

    WORKERS=$(
      kubectl -n "$NS" get endpointslices \
        -l kubernetes.io/service-name=jmeter-worker \
        -o jsonpath='{range .items[*].endpoints[?(@.conditions.ready==true)]}{.addresses[0]}{"\n"}{end}' |
      sort -u |
      paste -sd, -
    )

    READY=$(
      echo "$WORKERS" |
      tr ',' '\n' |
      grep -c . || true
    )

    [ "$READY" -eq "$NUM_WORKERS" ] && break

    sleep 2
  done

  echo "Workers ready: $WORKERS"
fi

IMAGEN=$(
  kubectl -n "$NS" get deploy jmeter-worker \
    -o jsonpath='{.spec.template.spec.containers[0].image}' \
    2>/dev/null || true
)

POLITICA=$(
  kubectl -n "$NS" get deploy jmeter-worker \
    -o jsonpath='{.spec.template.spec.containers[0].imagePullPolicy}' \
    2>/dev/null || true
)

if [ "$LOAD_MODE" = "steps" ]; then

  IMAGEN="${STORM_STEPS_IMAGE:-storm-jmeter-steps:latest}"
  POLITICA="${STORM_STEPS_PULL_POLICY:-Never}"

  STEP_CONFIG="../steps-output/steps.properties"

  if [ ! -f "$STEP_CONFIG" ]; then
    echo "Step configuration not found: $STEP_CONFIG"
    exit 1
  fi

  kubectl -n "$NS" create configmap storm-steps-config \
    --from-file=steps.properties="$STEP_CONFIG" \
    --dry-run=client -o yaml |
    kubectl apply -f -

  echo "Step configuration loaded."

  # Refresh the scripts used by the JMeter Job.
  kubectl -n "$NS" create configmap jmeter-scripts \
    --from-file=ejecutar-y-evaluar.sh \
    --from-file=backend-listener.xml \
    --dry-run=client -o yaml |
    kubectl apply -f -

  echo "JMeter scripts updated."
fi

kubectl -n "$NS" delete job jmeter \
  --ignore-not-found

sed \
  -e "s/__LOAD_MODE__/$LOAD_MODE/g" \
  -e "s/__ESCENARIO__/$ESCENARIO/g" \
  -e "s/__PLAN__/$PLAN/g" \
  -e "s/__HOST__/$HOST/g" \
  -e "s/__ID__/$ID/g" \
  -e "s/__PUERTO__/$PUERTO/g" \
  -e "s/__WORKERS__/$WORKERS/g" \
  -e "s|image: lab-jmeter:latest|image: ${IMAGEN:-lab-jmeter:latest}|" \
  -e "s|imagePullPolicy: Never|imagePullPolicy: ${POLITICA:-Never}|" \
  -e "s/__MAX_ERRORES_PCT__/$MAX_ERRORES_PCT/g" \
  -e "s/__MAX_P95_MS__/$MAX_P95_MS/g" \
  jmeter-job.yaml |
  kubectl apply -f -

echo
echo "Starting load test..."
echo "Mode: $LOAD_MODE"
echo "Profile: $ESCENARIO"

if [ "$LOAD_MODE" = "steps" ]; then

  echo "Step configuration:"

  grep -v '^#' \
    "../steps-output/steps.properties" |
    grep . || true

else

  echo "Ramp configuration:"

  grep -v '^#' \
    "escenarios/$ESCENARIO.properties" |
    grep . || true
fi

echo "Dashboard: http://localhost:30000/d/lab-jmeter-k8s"

kubectl -n "$NS" wait \
  --for=condition=ready \
  pod -l job-name=jmeter \
  --timeout=120s >/dev/null 2>&1 || true

kubectl -n "$NS" logs -f job/jmeter || true

ESTADO="/"

for i in $(seq 1 30); do

  ESTADO=$(
    kubectl -n "$NS" get job jmeter \
      -o jsonpath='{.status.succeeded}/{.status.failed}' \
      2>/dev/null || echo borrado
  )

  [ "$ESTADO" != "/" ] && break

  sleep 1
done

if [ "$NUM_WORKERS" -gt 0 ]; then

  kubectl -n "$NS" scale deploy jmeter-worker \
    --replicas=0 >/dev/null

  echo "Workers stopped."
fi

mkdir -p resultados

POD=$(
  kubectl -n "$NS" get pod -l app=resultados \
    -o jsonpath='{.items[0].metadata.name}'
)

if kubectl -n "$NS" cp \
    "$POD:/resultados/$ID" \
    "resultados/$ID" >/dev/null 2>&1
then

  echo "Results saved in k8s/resultados/$ID"

else

  echo "Could not copy results from Kubernetes."
fi

if [ -f "resultados/$ID/abortada.txt" ]; then

  echo "TEST ABORTED:"
  cat "resultados/$ID/abortada.txt"

  exit 3
fi

case "$ESTADO" in

  1/*)
    echo "TEST PASSED"
    ;;

  */1)
    echo "TEST FAILED"
    exit 1
    ;;

  *)
    echo "Unknown Job status."
    kubectl -n "$NS" describe job jmeter
    exit 2
    ;;
esac
