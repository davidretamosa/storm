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
    --workers)   NUM_WORKERS="${2:?Uso: --workers N}"; shift 2 ;;
    --workers=*) NUM_WORKERS="${1#--workers=}"; shift ;;
    --mode) LOAD_MODE="${2:?Uso: --mode ramp|steps}"; shift 2 ;;
    --mode=*) LOAD_MODE="${1#--mode=}"; shift ;;
    *)           POSICIONALES="$POSICIONALES $1"; shift ;;
  esac
done
set -- $POSICIONALES
ESCENARIO="${1:-humo}"
OBJETIVO="${2:-app}"
case "$NUM_WORKERS" in
  ''|*[!0-9]*) echo "--workers necesita un número (0 = sin workers)"; exit 1 ;;
esac

if [ "$LOAD_MODE" = ramp ] && [ ! -f "escenarios/$ESCENARIO.properties" ]; then
  echo "No existe el escenario '$ESCENARIO'. Disponibles:"
  ls escenarios | sed 's/\.properties$//; s/^/  /'
  exit 1
fi

case "$LOAD_MODE" in
  ramp) ;;
  steps)
    case "$ESCENARIO" in
      gentle|standard|fast|custom) ;;
      *) echo "Perfil Step Load desconegut: $ESCENARIO"; exit 1 ;;
    esac
    STEP_CONFIG="../steps-output/steps.properties"
    [ -s "$STEP_CONFIG" ] || {
      echo "Falta la configuració Step Load."
      exit 1
    }
    ;;
  *)
    echo "Mode desconegut: $LOAD_MODE"
    exit 1
    ;;
esac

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


# Configurar la parada independent abans de la prova.
if [ "$LOAD_MODE" = steps ]; then
  python3 ../scenario_generator/configure_autostop.py \
    "$STEP_CONFIG" || exit 2
fi


JOB_ESCENARIO="$ESCENARIO"

if [ "$LOAD_MODE" = steps ]; then
  # El JMX defineix els usuaris; el fitxer normal
  # només proporciona propietats auxiliars.
  JOB_ESCENARIO=normal
  MAX_ERRORES_PCT=$(sed -n 's/^max_error_percent=//p' "$STEP_CONFIG")
  MAX_P95_MS=$(sed -n 's/^max_p95_ms=//p' "$STEP_CONFIG")
  [ -n "$MAX_ERRORES_PCT" ] && [ -n "$MAX_P95_MS" ] || {
    echo "Falten els límits de Step Load."
    exit 1
  }
fi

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
  if [ "$LOAD_MODE" = steps ]; then
    VUSERS=$(sed -n 's/^max_virtual_users=//p' "$STEP_CONFIG" | tr -d '\r ')
  else
    VUSERS=$(sed -n 's/^vusers=//p' "escenarios/$ESCENARIO.properties" | tr -d '\r ')
  fi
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

# Comprovar que han aparegut tots els workers demanats.
if [ "$NUM_WORKERS" -gt 0 ]; then
  READY=$(printf '%s' "$WORKERS" | tr ',' '\n' | grep -c . || true)
  if [ "$READY" -ne "$NUM_WORKERS" ]; then
    echo "ERROR: només hi ha $READY de $NUM_WORKERS workers."
    kubectl -n "$NS" scale deploy jmeter-worker --replicas=0
    exit 2
  fi
fi

if [ "$LOAD_MODE" = steps ]; then
  # Recuperar exactament el pla que utilitzaria
  # l'execució normal.
  STEP_BASE=$(mktemp /tmp/storm-base-XXXXXX)
  STEP_JMX=$(mktemp /tmp/storm-steps-XXXXXX)

  kubectl -n "$NS" get configmap "$PLAN" \
    -o 'jsonpath={.data.plan\.jmx}' > "$STEP_BASE"

  if [ ! -s "$STEP_BASE" ]; then
    echo "ERROR: no s'ha pogut obtenir el pla JMeter."
    exit 2
  fi

  if [ "$NUM_WORKERS" -eq 0 ]; then
    STEP_WORKERS=1
  else
    STEP_WORKERS="$NUM_WORKERS"
  fi

  PYTHONPATH=.. python3 -m scenario_generator.generate_step_jmx \
    --plan "$STEP_BASE" \
    --config "$STEP_CONFIG" \
    --output "$STEP_JMX" \
    --workers "$STEP_WORKERS"

  # El Job muntarà aquest pla, no el pla original.
  kubectl -n "$NS" create configmap storm-step-plan \
    --from-file=plan.jmx="$STEP_JMX" \
    --dry-run=client -o yaml | kubectl apply -f -

  # Publicar l'executor local actualitzat.
  kubectl -n "$NS" create configmap jmeter-scripts \
    --from-file=ejecutar-y-evaluar.sh \
    --from-file=backend-listener.xml \
    --dry-run=client -o yaml | kubectl apply -f -

  PLAN=storm-step-plan
  rm -f "$STEP_BASE" "$STEP_JMX"
fi

# El master usa la misma imagen que los workers: la local (lab-jmeter) o la del registro si el
# laboratorio se desplegó con REGISTRO=... ./desplegar.sh
IMAGEN=$(kubectl -n "$NS" get deploy jmeter-worker -o jsonpath='{.spec.template.spec.containers[0].image}' 2>/dev/null || true)
POLITICA=$(kubectl -n "$NS" get deploy jmeter-worker -o jsonpath='{.spec.template.spec.containers[0].imagePullPolicy}' 2>/dev/null || true)

# Un Job no se puede volver a ejecutar: se borra el anterior y se crea otro
kubectl -n "$NS" delete job jmeter --ignore-not-found
sed -e "s/__LOAD_MODE__/$LOAD_MODE/g" -e "s/__ESCENARIO__/$JOB_ESCENARIO/g" -e "s/__PLAN__/$PLAN/g" -e "s/__HOST__/$HOST/g" -e "s/__ID__/$ID/g" \
    -e "s/__PUERTO__/$PUERTO/g" \
    -e "s/__WORKERS__/$WORKERS/g" \
    -e "s|image: lab-jmeter:latest|image: ${IMAGEN:-lab-jmeter:latest}|" \
    -e "s|imagePullPolicy: Never|imagePullPolicy: ${POLITICA:-Never}|" \
    -e "s/__MAX_ERRORES_PCT__/$MAX_ERRORES_PCT/g" -e "s/__MAX_P95_MS__/$MAX_P95_MS/g" jmeter-job.yaml | kubectl apply -f -

echo "Escenario '$ESCENARIO' contra $OBJETIVO en marcha:"
if [ "$LOAD_MODE" = steps ]; then
  grep -v '^#' "$STEP_CONFIG" | grep . | sed 's/^/  /'
else
  grep -v '^#' "escenarios/$ESCENARIO.properties" | grep . | sed 's/^/  /'
fi
echo "Dashboard: http://localhost:30000/d/lab-jmeter-k8s"
kubectl -n "$NS" wait --for=condition=ready pod -l job-name=jmeter --timeout=120s >/dev/null 2>&1 || true
kubectl -n "$NS" logs -f job/jmeter || true

# Esperar el resultat del Job. La parada independent
# pot eliminar el Job, i això no ha de trencar el launcher.
ESTADO="pendent"

for i in $(seq 1 7200); do
  if RESULTADO=$(kubectl -n "$NS" get job jmeter \
      -o jsonpath='{.status.succeeded}/{.status.failed}' \
      2>/dev/null); then
    case "$RESULTADO" in
      1/*|*/1)
        ESTADO="$RESULTADO"
        break
        ;;
    esac
  else
    ESTADO="eliminat"
    break
  fi
  sleep 1
done

# Alliberar els workers també si el Job ha estat eliminat.
if [ "$NUM_WORKERS" -gt 0 ]; then
  if kubectl -n "$NS" scale deploy jmeter-worker \
      --replicas=0 >/dev/null; then
    echo "Workers apagados."
  else
    echo "AVÍS: no s'han pogut apagar els workers."
  fi
fi

# Recuperar els resultats, sense interrompre el control
# del veredicte si el fitxer no es pot copiar.
mkdir -p resultados

POD=$(kubectl -n "$NS" get pod -l app=resultados \
  -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || true)

if [ -n "$POD" ] && kubectl -n "$NS" cp \
    "$POD:/resultados/$ID" \
    "resultados/$ID" >/dev/null 2>&1; then
  echo "Resultados guardados en k8s/resultados/$ID"
else
  echo "AVÍS: no s'han pogut copiar els resultats."
fi

# Primer comprovar si el servei independent ha marcat
# la prova com a avortada.
ABORTADA="resultados/$ID/abortada.txt"

if [ -f "$ABORTADA" ]; then
  echo "VEREDICTO: PRUEBA ABORTADA"
  echo "Motiu:"
  cat "$ABORTADA"
  exit 3
fi

# Si la còpia ha fallat, comprovar també el fitxer
# directament al volum de resultats, sense modificar-lo.
if [ -n "$POD" ]; then
  MOTIVO=$(kubectl -n "$NS" exec "$POD" -- \
    cat "/resultados/$ID/abortada.txt" 2>/dev/null || true)

  if [ -n "$MOTIVO" ]; then
    echo "VEREDICTO: PRUEBA ABORTADA"
    echo "Motiu: $MOTIVO"
    exit 3
  fi
fi

# No declarar mai una prova superada si el Job
# ha desaparegut o no tenim el seu resultat final.
case "$ESTADO" in
  1/*)
    echo "VEREDICTO: PRUEBA SUPERADA"
    exit 0
    ;;
  */1)
    echo "VEREDICTO: PRUEBA NO SUPERADA"
    exit 1
    ;;
  eliminat)
    echo "Job eliminat sense motiu d'avortament verificable."
    echo "VEREDICTO: RESULTAT INDETERMINAT"
    exit 2
    ;;
  *)
    echo "No s'ha pogut determinar el resultat final del Job."
    echo "VEREDICTO: RESULTAT INDETERMINAT"
    exit 2
    ;;
esac
