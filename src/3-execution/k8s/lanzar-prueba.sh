#!/bin/sh
# Lanza una prueba de carga (Job de JMeter) y muestra su salida en directo.
# Uso, desde src/3-execution/k8s:  ./lanzar-prueba.sh [escenario] [app|storm] [--workers N]
#   escenario: humo (por defecto), normal, pico o estres (escenarios/*.properties)
#   objetivo:  app     app de prueba con su plan (por defecto)
#              storm   la app objetivo (./desplegar-objetivo.sh) con el plan de 2-processing
#                      (./cargar-plan.sh); JMeter recibe host=objetivo y el puerto de la app
#   --workers N  prueba distribuida: Kubernetes arranca N workers de JMeter (jmeter-workers.yaml),
#                la carga se reparte entre ellos y al terminar se vuelven a apagar.
#                Sin la opción, un solo pod de JMeter genera toda la carga (como siempre).
set -e
cd "$(dirname "$0")"
# En Git Bash (Windows) evita que rutas como pod:/resultados se conviertan a rutas de Windows
export MSYS_NO_PATHCONV=1
NS=lab-jmeter

# Argumentos: escenario y objetivo por posición; --workers N en cualquier sitio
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
  ramp|steps) ;;
  *)
    echo "Invalid load mode: $LOAD_MODE"
    echo "Available modes: ramp, steps"
    exit 1
    ;;
esac
ESCENARIO="${1:-humo}"
OBJETIVO="${2:-app}"
case "$NUM_WORKERS" in
  ''|*[!0-9]*) echo "--workers necesita un número (0 = sin workers)"; exit 1 ;;
esac


if [ "$LOAD_MODE" = "ramp" ]; then

  # Existing Continuous Ramp scenarios
  if [ ! -f "escenarios/$ESCENARIO.properties" ]; then
    echo "Unknown ramp scenario: $ESCENARIO"
    exit 1
  fi

else

  # Step Load profiles
  case "$ESCENARIO" in
    gentle|standard|fast|custom) ;;
    *)
      echo "Unknown step profile: $ESCENARIO"
      exit 1
      ;;
  esac

  # Dynamic controller currently uses one JMeter engine.
  if [ "$NUM_WORKERS" -gt 0 ]; then
    echo "Distributed workers are not supported for Step Load."
    exit 1
  fi

fi


# Plan (ConfigMap), app a la que apunta JMeter y criterios de aprobado de cada objetivo
case "$OBJETIVO" in
  app)     PLAN=jmeter-plan;         HOST=app;      CRITERIOS=app ;;
  storm)   PLAN=jmeter-plan-storm;   HOST=objetivo; CRITERIOS=objetivo
           if ! kubectl -n "$NS" get configmap jmeter-plan-storm >/dev/null 2>&1; then
             echo "Aún no hay plan cargado: ejecuta ./cargar-plan.sh <fichero.jmx>"
             exit 1
           fi ;;
  *)       echo "Objetivo desconocido '$OBJETIVO': usa app o storm"; exit 1 ;;
esac
if [ "$HOST" = objetivo ] && ! kubectl -n "$NS" get deploy objetivo >/dev/null 2>&1; then
  echo "No hay app objetivo desplegada: ./desplegar-objetivo.sh --imagen <imagen> | --jar <fichero.jar>"
  exit 1
fi
# Puerto en el que escucha la app (el de su Service); el plan lo recibe como ${__P(port)}
PUERTO=$(kubectl -n "$NS" get svc "$HOST" -o jsonpath='{.spec.ports[0].port}')

# Criterios de aprobado (MAX_ERRORES_PCT y MAX_P95_MS)
. "criterios/$CRITERIOS.properties"

# Cada prueba guarda sus resultados en su propia carpeta
ID="$ESCENARIO-$OBJETIVO-$(date +%Y%m%d-%H%M%S)"

# Prueba distribuida: se piden N workers a Kubernetes y se espera a que estén listos
WORKERS=""
if [ "$NUM_WORKERS" -gt 0 ]; then
  if ! kubectl -n "$NS" get deploy jmeter-worker >/dev/null 2>&1; then
    echo "Los workers no están desplegados: ./desplegar.sh (o kubectl apply -f jmeter-workers.yaml)"
    exit 1
  fi
  # No tiene sentido tener más workers que usuarios (cada worker lleva al menos uno)
  VUSERS=$(sed -n 's/^vusers=//p' "escenarios/$ESCENARIO.properties" | tr -d '\r ')
  if [ -n "$VUSERS" ] && [ "$NUM_WORKERS" -gt "$VUSERS" ]; then
    echo "El escenario '$ESCENARIO' tiene $VUSERS usuarios: se usan $VUSERS workers en lugar de $NUM_WORKERS."
    NUM_WORKERS=$VUSERS
  fi
  ID="$ESCENARIO-$OBJETIVO-${NUM_WORKERS}workers-$(date +%Y%m%d-%H%M%S)"
  echo "Arrancando $NUM_WORKERS workers de JMeter..."
  kubectl -n "$NS" scale deploy jmeter-worker --replicas="$NUM_WORKERS" >/dev/null
  kubectl -n "$NS" rollout status deploy jmeter-worker --timeout=180s >/dev/null
  # IPs de los workers listos, según el Service jmeter-worker (no incluye los que se están apagando)
  for i in $(seq 1 30); do
    WORKERS=$(kubectl -n "$NS" get endpointslices -l kubernetes.io/service-name=jmeter-worker \
      -o jsonpath='{range .items[*].endpoints[?(@.conditions.ready==true)]}{.addresses[0]}{"\n"}{end}' | sort -u | paste -sd, -)
    [ "$(echo "$WORKERS" | tr ',' '\n' | grep -c .)" -eq "$NUM_WORKERS" ] && break
    sleep 2
  done
  echo "Workers listos: $WORKERS"
fi

# El master usa la misma imagen que los workers: la local (lab-jmeter) o la del registro si el
# laboratorio se desplegó con REGISTRO=... ./desplegar.sh
IMAGEN=$(kubectl -n "$NS" get deploy jmeter-worker -o jsonpath='{.spec.template.spec.containers[0].image}' 2>/dev/null || true)
POLITICA=$(kubectl -n "$NS" get deploy jmeter-worker -o jsonpath='{.spec.template.spec.containers[0].imagePullPolicy}' 2>/dev/null || true)

# Select the JMeter image according to the load mode
if [ "$LOAD_MODE" = "steps" ]; then
  IMAGEN="${STORM_STEPS_IMAGE:-storm-jmeter-steps:latest}"
  POLITICA="${STORM_STEPS_PULL_POLICY:-Never}"
fi

# Load Step configuration into Kubernetes
if [ "$LOAD_MODE" = "steps" ]; then
  STEP_CONFIG="../steps-output/steps.properties"

  if [ ! -f "$STEP_CONFIG" ]; then
    echo "Step configuration not found: $STEP_CONFIG"
    exit 1
  fi

  kubectl -n "$NS" create configmap storm-steps-config \
    --from-file=steps.properties="$STEP_CONFIG" \
    --dry-run=client -o yaml | kubectl apply -f -

  echo "Step configuration loaded."
fi

# Un Job no se puede volver a ejecutar: se borra el anterior y se crea otro
kubectl -n "$NS" delete job jmeter --ignore-not-found
sed -e "s/__LOAD_MODE__/$LOAD_MODE/g" \
    -e "s/__ESCENARIO__/$ESCENARIO/g" -e "s/__PLAN__/$PLAN/g" -e "s/__HOST__/$HOST/g" -e "s/__ID__/$ID/g" \
    -e "s/__PUERTO__/$PUERTO/g" \
    -e "s/__WORKERS__/$WORKERS/g" \
    -e "s|image: lab-jmeter:latest|image: ${IMAGEN:-lab-jmeter:latest}|" \
    -e "s|imagePullPolicy: Never|imagePullPolicy: ${POLITICA:-Never}|" \
    -e "s/__MAX_ERRORES_PCT__/$MAX_ERRORES_PCT/g" -e "s/__MAX_P95_MS__/$MAX_P95_MS/g" jmeter-job.yaml | kubectl apply -f -


echo "Starting load test..."
echo "Mode: $LOAD_MODE"
echo "Profile: $ESCENARIO"

if [ "$LOAD_MODE" = "steps" ]; then
  echo "Step configuration:"
  grep -v '^#' "../steps-output/steps.properties" | grep . || true
else
  echo "Ramp configuration:"
  grep -v '^#' "escenarios/$ESCENARIO.properties" | grep . || true
fi

echo "Dashboard: http://localhost:30000/d/lab-jmeter-k8s"

kubectl -n "$NS" wait --for=condition=ready pod -l job-name=jmeter --timeout=120s >/dev/null 2>&1 || true
# Si la prueba se para a la fuerza (se borra el Job) los logs se cortan con error:
# se sigue igual para copiar lo que haya dado tiempo a guardar
kubectl -n "$NS" logs -f job/jmeter || true

# logs -f termina cuando acaba el pod; se espera a que el Job tenga su estado final
for i in $(seq 1 30); do
    ESTADO=$(kubectl -n "$NS" get job jmeter -o jsonpath='{.status.succeeded}/{.status.failed}' 2>/dev/null || echo borrado)
  [ "$ESTADO" != "/" ] && break
  sleep 1
done

# Los workers solo hacen falta durante la prueba: se vuelven a 0 para liberar memoria
if [ "$NUM_WORKERS" -gt 0 ]; then
  kubectl -n "$NS" scale deploy jmeter-worker --replicas=0 >/dev/null
  echo "Workers apagados."
fi

# Copia los resultados del disco del clúster al equipo (desde el pod auxiliar "resultados")
mkdir -p resultados
POD=$(kubectl -n "$NS" get pod -l app=resultados -o jsonpath='{.items[0].metadata.name}')
if kubectl -n "$NS" cp "$POD:/resultados/$ID" "resultados/$ID" >/dev/null 2>&1; then
  echo "Resultados guardados en k8s/resultados/$ID (informe: informe/index.html)"
else
  echo "No se pudieron copiar los resultados (siguen en el disco jmeter-resultados del clúster)"
fi

# Prueba parada antes de tiempo (a mano, con el botón rojo o por una alerta):
# quien la para deja abortada.txt y el veredicto no cuenta
if [ -f "resultados/$ID/abortada.txt" ]; then
  echo "Prueba '$ESCENARIO' contra $OBJETIVO: ABORTADA (parada $(cat "resultados/$ID/abortada.txt"))."
  [ "$ESTADO" = borrado ] && echo "Sin informe HTML: se puede generar con el .jtl (jmeter -g resultados.jtl -o informe)."
  exit 3
fi

case "$ESTADO" in
  1/*) echo "Prueba '$ESCENARIO' contra $OBJETIVO: SUPERADA." ;;
  */1) echo "Prueba '$ESCENARIO' contra $OBJETIVO: NO SUPERADA (detalle arriba)."; exit 1 ;;
  *)   echo "No se pudo saber el resultado. Revisa: kubectl -n $NS describe job jmeter"; exit 2 ;;
esac
