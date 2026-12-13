#!/bin/sh
# Lanza una prueba de carga (Job de JMeter) y muestra su salida en directo.
# Uso, en pcb desde lab-distribuido/cluster-bc:
#   ./lanzar-prueba.sh [escenario] [externo] [--workers N] [--host IP] [--puerto N]
#   escenario: humo (por defecto), normal, pico, estres... (escenarios/*.properties)
#   objetivo:  externo  (el único) la app de PC A, fuera de este clúster, con el plan de
#                       2-processing (./cargar-plan.sh); JMeter recibe host y port
#   --host IP     dónde está la app (por defecto 192.168.10.1, PC A)
#   --puerto N    su puerto (por defecto 30081, el NodePort de la bankapp en PC A)
#   --workers N  prueba distribuida: Kubernetes arranca N workers de JMeter (jmeter-workers.yaml),
#                la carga se reparte entre ellos y al terminar se vuelven a apagar.
#                Sin la opción, un solo pod de JMeter genera toda la carga (como siempre).
#                Los recursos de cada worker se eligen con ./desplegar.sh --worker-ram/--worker-cpu;
#                antes de arrancar se comprueba que caben N (./nodos.sh) y se muestra en qué nodo va cada uno.
#   --mode M     ramp (por defecto): el escenario de escenarios/*.properties
#                steps: carga por escalones (Step Load, ../../scenario_generator). El escenario es el
#                perfil (gentle, standard, fast o custom) y la configuración sale de
#                steps-output/steps.properties (la escribe el menú: python3 -m scenario_generator.menu)
set -e
cd "$(dirname "$0")"
# En Git Bash (Windows) evita que rutas como pod:/resultados se conviertan a rutas de Windows
export MSYS_NO_PATHCONV=1
NS=lab-jmeter

# Argumentos: escenario y objetivo por posición; --workers N en cualquier sitio
NUM_WORKERS=0
LOAD_MODE=ramp
HOST=192.168.10.1
PUERTO=30081
POSICIONALES=""
while [ $# -gt 0 ]; do
  case "$1" in
    --workers)   NUM_WORKERS="${2:?Usage: --workers N}"; shift 2 ;;
    --workers=*) NUM_WORKERS="${1#--workers=}"; shift ;;
    --host)      HOST="${2:?Usage: --host IP}"; shift 2 ;;
    --puerto)    PUERTO="${2:?Usage: --puerto N}"; shift 2 ;;
    --mode)      LOAD_MODE="${2:?Usage: --mode ramp|steps}"; shift 2 ;;
    --mode=*)    LOAD_MODE="${1#--mode=}"; shift ;;
    *)           POSICIONALES="$POSICIONALES $1"; shift ;;
  esac
done
set -- $POSICIONALES
ESCENARIO="${1:-humo}"
OBJETIVO="${2:-externo}"
case "$NUM_WORKERS" in
  ''|*[!0-9]*) echo "--workers needs a number (0 = no workers)"; exit 1 ;;
esac

# Generador de escalones (Step Load): en el repo está en src/3-execution/scenario_generator,
# dos carpetas por encima de esta. En pcb hay que copiarlo igual: junto a lab-distribuido.
GENERADOR_DIR="$(cd ../.. && pwd)"
STEP_CONFIG="steps-output/steps.properties"
# Servicio de parada (parada.yaml): NodePort 30082 del nodo controller (pcb)
export STORM_PARADA_URL="${STORM_PARADA_URL:-http://192.168.10.2:30082}"

case "$LOAD_MODE" in
  ramp)
    if [ ! -f "escenarios/$ESCENARIO.properties" ]; then
      echo "Scenario '$ESCENARIO' does not exist. Available:"
      ls escenarios | sed 's/\.properties$//; s/^/  /'
      exit 1
    fi ;;
  steps)
    case "$ESCENARIO" in
      gentle|standard|fast|custom) ;;
      *) echo "Unknown step profile '$ESCENARIO': use gentle, standard, fast or custom"; exit 1 ;;
    esac
    [ -s "$STEP_CONFIG" ] || { echo "$STEP_CONFIG is missing: create it with the menu (python3 -m scenario_generator.menu)"; exit 1; }
    [ -f "$GENERADOR_DIR/scenario_generator/generate_step_jmx.py" ] || {
      echo "The step generator is not in $GENERADOR_DIR/scenario_generator (copy it next to lab-distribuido)"; exit 1; }
    command -v python3 >/dev/null || { echo "python3 is required for steps mode"; exit 1; } ;;
  *) echo "Unknown mode '$LOAD_MODE': use ramp or steps"; exit 1 ;;
esac

# Plan (ConfigMap) y criterios de aprobado. La app no está en este clúster: está en PC A
# (host y puerto de arriba), así que no se busca su Service como en k8s/.
case "$OBJETIVO" in
  externo) PLAN=jmeter-plan-storm; CRITERIOS=objetivo
           if ! kubectl -n "$NS" get configmap jmeter-plan-storm >/dev/null 2>&1; then
             echo "No plan loaded yet: run ./cargar-plan.sh <file.jmx>"
             exit 1
           fi ;;
  *)       echo "Unknown target '$OBJETIVO': the distributed lab only has externo"; exit 1 ;;
esac
# ¿Responde la app de PC A? Si no, la prueba solo daría errores
if command -v curl >/dev/null; then
  CODIGO=$(curl -s -o /dev/null -m 5 -w '%{http_code}' "http://$HOST:$PUERTO/actuator/health/readiness" || true)
  if [ "$CODIGO" != 200 ]; then
    echo "The app does not respond at http://$HOST:$PUERTO/actuator/health/readiness (code: ${CODIGO:-none})."
    echo "Check PC A (../pc-a/desplegar.sh), the network and the Windows firewall."
    exit 1
  fi
fi
echo "PC A app: http://$HOST:$PUERTO (responding)"

# Criterios de aprobado (MAX_ERRORES_PCT y MAX_P95_MS)
. "criterios/$CRITERIOS.properties"

# Escalones: los criterios salen de steps.properties, el Job usa escenarios/normal.properties solo
# para las propiedades auxiliares (los usuarios los pone el plan generado) y antes de la prueba
# se configura la autoparada del servicio de parada con esos mismos límites.
JOB_ESCENARIO="$ESCENARIO"
if [ "$LOAD_MODE" = steps ]; then
  JOB_ESCENARIO=normal
  MAX_ERRORES_PCT=$(sed -n 's/^max_error_percent=//p' "$STEP_CONFIG" | tr -d '\r ')
  MAX_P95_MS=$(sed -n 's/^max_p95_ms=//p' "$STEP_CONFIG" | tr -d '\r ')
  [ -n "$MAX_ERRORES_PCT" ] && [ -n "$MAX_P95_MS" ] || { echo "max_error_percent or max_p95_ms is missing in $STEP_CONFIG"; exit 1; }
  python3 "$GENERADOR_DIR/scenario_generator/configure_autostop.py" "$STEP_CONFIG" || {
    echo "Could not configure autostop at $STORM_PARADA_URL (is the stop service deployed? kubectl -n $NS get pods -l app=parada)"
    exit 2
  }
fi

# Cada prueba guarda sus resultados en su propia carpeta
ID="$ESCENARIO-$OBJETIVO-$(date +%Y%m%d-%H%M%S)"

# Prueba distribuida: se piden N workers a Kubernetes y se espera a que estén listos
WORKERS=""
if [ "$NUM_WORKERS" -gt 0 ]; then
  if ! kubectl -n "$NS" get deploy jmeter-worker >/dev/null 2>&1; then
    echo "The workers are not deployed: ./desplegar.sh"
    exit 1
  fi
  # No tiene sentido tener más workers que usuarios (cada worker lleva al menos uno)
  if [ "$LOAD_MODE" = steps ]; then
    VUSERS=$(sed -n 's/^max_virtual_users=//p' "$STEP_CONFIG" | tr -d '\r ')
  else
    VUSERS=$(sed -n 's/^vusers=//p' "escenarios/$ESCENARIO.properties" | tr -d '\r ')
  fi
  if [ -n "$VUSERS" ] && [ "$NUM_WORKERS" -gt "$VUSERS" ]; then
    echo "Scenario '$ESCENARIO' has $VUSERS users: using $VUSERS workers instead of $NUM_WORKERS."
    NUM_WORKERS=$VUSERS
  fi
  ID="$ESCENARIO-$OBJETIVO-${NUM_WORKERS}workers-$(date +%Y%m%d-%H%M%S)"
  # ¿Caben N workers del tamaño configurado (desplegar.sh --worker-ram/--worker-cpu)?
  # En cada nodo de inyección caben tantos como permita lo libre (./nodos.sh). Si ya hay workers
  # arrancados (una prueba anterior a medias), sus reservas cuentan como ocupadas: no se comprueba.
  if [ "$(kubectl -n "$NS" get deploy jmeter-worker -o jsonpath='{.spec.replicas}')" = 0 ]; then
    RESERVA=$(kubectl -n "$NS" get deploy jmeter-worker -o jsonpath='{.spec.template.spec.containers[0].resources.requests.cpu} {.spec.template.spec.containers[0].resources.requests.memory}')
    CABEN=$(./nodos.sh --datos | awk -v reserva="$RESERVA" '
      function cpu(v) { if (v ~ /m$/) return substr(v, 1, length(v) - 1) / 1000; return v + 0 }
      function mem(v,  n) { n = v + 0; if (v ~ /Ki$/) return n / 1024; if (v ~ /Mi$/) return n
                            if (v ~ /Gi$/) return n * 1024; return n / 1048576 }
      BEGIN { split(reserva, r, " "); c = cpu(r[1]); m = mem(r[2]) }
      { a = (c > 0) ? int($3 / c) : 999; b = (m > 0) ? int($5 / m) : 999; total += (a < b ? a : b) }
      END { print total + 0 }')
    if [ "$NUM_WORKERS" -gt "$CABEN" ]; then
      echo "You asked for $NUM_WORKERS workers, but only $CABEN fit in the free resources of the injection nodes"
      echo "(each worker requests: CPU ${RESERVA% *}, RAM ${RESERVA#* }):"
      ./nodos.sh
      echo "Use --workers $CABEN, smaller workers (./desplegar.sh --worker-ram ... --worker-cpu ...),"
      echo "give the injection nodes more resources or add a node with rol=worker. ./dimensionar.sh suggests options."
      exit 1
    fi
  fi
  echo "Starting $NUM_WORKERS JMeter workers..."
  kubectl -n "$NS" scale deploy jmeter-worker --replicas="$NUM_WORKERS" >/dev/null
  if ! kubectl -n "$NS" rollout status deploy jmeter-worker --timeout=180s >/dev/null; then
    echo "The workers did not start within 3 minutes:"
    kubectl -n "$NS" get pods -l app=jmeter-worker -o wide
    echo "(Pending = they do not fit on any node; see: kubectl -n $NS describe pod -l app=jmeter-worker)"
    kubectl -n "$NS" scale deploy jmeter-worker --replicas=0 >/dev/null
    exit 1
  fi
  echo "Where each worker runs:"
  kubectl -n "$NS" get pods -l app=jmeter-worker --field-selector=status.phase=Running \
    -o custom-columns='  WORKER:.metadata.name,NODE:.spec.nodeName,CPU:.spec.containers[0].resources.requests.cpu,RAM:.spec.containers[0].resources.requests.memory'
  # IPs de los workers listos, según el Service jmeter-worker (no incluye los que se están apagando)
  for i in $(seq 1 30); do
    WORKERS=$(kubectl -n "$NS" get endpointslices -l kubernetes.io/service-name=jmeter-worker \
      -o jsonpath='{range .items[*].endpoints[?(@.conditions.ready==true)]}{.addresses[0]}{"\n"}{end}' | sort -u | paste -sd, -)
    [ "$(echo "$WORKERS" | tr ',' '\n' | grep -c .)" -eq "$NUM_WORKERS" ] && break
    sleep 2
  done
  echo "Workers ready: $WORKERS"
  # Si no han aparecido todos los pedidos, se para: el reparto de la carga cuenta con N
  LISTOS=$(printf '%s' "$WORKERS" | tr ',' '\n' | grep -c . || true)
  if [ "$LISTOS" -ne "$NUM_WORKERS" ]; then
    echo "Only $LISTOS of $NUM_WORKERS workers are ready: test cancelled."
    kubectl -n "$NS" scale deploy jmeter-worker --replicas=0 >/dev/null
    exit 2
  fi
fi

# Escalones: se genera el plan por escalones a partir del plan cargado (jmeter-plan-storm) y se
# publica como otro ConfigMap (storm-step-plan), que es el que monta el Job.
if [ "$LOAD_MODE" = steps ]; then
  STEP_BASE=$(mktemp /tmp/storm-base-XXXXXX)
  STEP_JMX=$(mktemp /tmp/storm-steps-XXXXXX)
  kubectl -n "$NS" get configmap "$PLAN" -o 'jsonpath={.data.plan\.jmx}' > "$STEP_BASE"
  [ -s "$STEP_BASE" ] || { echo "Could not read plan $PLAN from the cluster."; rm -f "$STEP_BASE" "$STEP_JMX"; exit 2; }
  STEP_WORKERS=$NUM_WORKERS
  [ "$STEP_WORKERS" -eq 0 ] && STEP_WORKERS=1
  PYTHONPATH="$GENERADOR_DIR" python3 -m scenario_generator.generate_step_jmx \
    --plan "$STEP_BASE" --config "$STEP_CONFIG" --output "$STEP_JMX" --workers "$STEP_WORKERS"
  # El plan por escalones lleva una copia de las peticiones por escalón y crece mucho (una prueba
  # de 1 h con escalones de 60 s pasa de 5 MB): va comprimido, porque un ConfigMap admite como
  # mucho 1 MiB. Se borra y se crea (no apply: apply guarda una copia en una anotación de 256 KB).
  gzip -9 -c "$STEP_JMX" > "$STEP_JMX.gz"
  TAMANO=$(wc -c < "$STEP_JMX.gz")
  if [ "$TAMANO" -gt 750000 ]; then
    echo "The step plan is too large even compressed ($TAMANO bytes; maximum ~750 KB)."
    echo "Use fewer steps: longer steps or a shorter maximum duration."
    rm -f "$STEP_BASE" "$STEP_JMX" "$STEP_JMX.gz"
    [ "$NUM_WORKERS" -gt 0 ] && kubectl -n "$NS" scale deploy jmeter-worker --replicas=0 >/dev/null
    exit 2
  fi
  kubectl -n "$NS" delete configmap storm-step-plan --ignore-not-found >/dev/null
  kubectl -n "$NS" create configmap storm-step-plan --from-file=plan.jmx.gz="$STEP_JMX.gz" >/dev/null
  # Por si ejecutar-y-evaluar.sh ha cambiado desde el último ./desplegar.sh
  kubectl -n "$NS" create configmap jmeter-scripts --from-file=ejecutar-y-evaluar.sh \
    --from-file=backend-listener.xml --dry-run=client -o yaml | kubectl apply -f - >/dev/null
  rm -f "$STEP_BASE" "$STEP_JMX" "$STEP_JMX.gz"
  PLAN=storm-step-plan
fi

# El master usa la misma imagen que los workers (la que puso desplegar.sh, con su ETIQUETA)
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

echo "Scenario '$ESCENARIO' ($LOAD_MODE) against $OBJETIVO running:"
if [ "$LOAD_MODE" = steps ]; then
  grep -v '^#' "$STEP_CONFIG" | grep . | sed 's/^/  /'
else
  grep -v '^#' "escenarios/$ESCENARIO.properties" | grep . | sed 's/^/  /'
fi
IP_CONTROLLER=$(kubectl get nodes -l rol=controller -o jsonpath='{.items[0].status.addresses[?(@.type=="InternalIP")].address}')
echo "Dashboard: http://$IP_CONTROLLER:30000/d/lab-jmeter-k8s"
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
  echo "Workers stopped."
fi

# Copia los resultados del disco del clúster al equipo (desde el pod auxiliar "resultados")
mkdir -p resultados
POD=$(kubectl -n "$NS" get pod -l app=resultados -o jsonpath='{.items[0].metadata.name}')
if kubectl -n "$NS" cp "$POD:/resultados/$ID" "resultados/$ID" >/dev/null 2>&1; then
  echo "Results saved in cluster-bc/resultados/$ID (report: informe/index.html)"
else
  echo "Could not copy the results (they are still on the cluster's jmeter-resultados volume)"
fi

# Prueba parada antes de tiempo (a mano, con el botón rojo o por una alerta):
# quien la para deja abortada.txt y el veredicto no cuenta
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
