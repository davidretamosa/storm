#!/bin/sh
# Despliega el clúster 1 del lab distribuido (k3s con 2 nodos): JMeter master e InfluxDB y
# Grafana en el nodo con label rol=controller (pcb) y los workers de JMeter en el de
# rol=worker (pcc). La app (bankapp) y Prometheus NO van aquí: están en PC A (../pc-a).
# Uso, en pcb desde lab-distribuido/cluster-bc:
#   ./desplegar.sh [--worker-ram 3Gi] [--worker-cpu 2] [--worker-defecto] [--forzar]
# Se puede repetir: aplica solo los cambios.
#
# Recursos de CADA worker de JMeter (cuántos workers, lo dice lanzar-prueba.sh --workers N).
# Para saber cuánto hace falta para saturar la app: ./dimensionar.sh (solo propone; se elige aquí).
#   --worker-ram R    memoria del pod (3Gi, 1536Mi, 2.5Gi...). Se reserva entera en el nodo y es su
#                     límite; el heap de Java se calcula solo (~75 %). Mínimo 768Mi.
#   --worker-cpu C    CPU del pod (2, 1.5, 500m...). Se reserva y es su límite.
#   --worker-defecto  vuelve a los valores de siempre (heap 1 GiB; reserva 768Mi y 250m; límite 1,5 GiB)
#   --forzar          aplica aunque el worker no quepa en ningún nodo (se quedaría en Pending)
#   Sin ninguna opción se mantienen los recursos que ya tuvieran los workers.
#
# Imágenes: versiones fijas e imagePullPolicy IfNotPresent, para que la demo funcione sin
# internet si las imágenes ya están en los nodos (ver README). Las de storm (JMeter) vienen
# de ghcr.io/davidretamosa con la etiqueta ETIQUETA (sha-xxxxxxx = un commit concreto).
set -e
cd "$(dirname "$0")"
NS=lab-jmeter
REGISTRO=ghcr.io/davidretamosa
ETIQUETA="${ETIQUETA:-sha-d1f458f}"
# La parada (botón rojo) se publicó después: va con su propia etiqueta
ETIQUETA_PARADA="${ETIQUETA_PARADA:-sha-cbc0b85}"

WORKER_RAM=""; WORKER_CPU=""; DEFECTO=no; FORZAR=no
while [ $# -gt 0 ]; do
  case "$1" in
    --worker-ram)     WORKER_RAM="${2:?Usage: --worker-ram 3Gi}"; shift 2 ;;
    --worker-ram=*)   WORKER_RAM="${1#*=}"; shift ;;
    --worker-cpu)     WORKER_CPU="${2:?Usage: --worker-cpu 2}"; shift 2 ;;
    --worker-cpu=*)   WORKER_CPU="${1#*=}"; shift ;;
    --worker-defecto) DEFECTO=si; shift ;;
    --forzar)         FORZAR=si; shift ;;
    *) echo "Unknown option: $1 (see the header of desplegar.sh)"; exit 1 ;;
  esac
done
[ "$ETIQUETA" = latest ] && echo "Warning: ETIQUETA=latest. For the demo, pin a version: ETIQUETA=sha-xxxxxxx ./desplegar.sh"

# Cada componente va a un nodo concreto (nodeSelector rol=...): sin las labels, los pods no arrancan
for rol in controller worker; do
  if [ -z "$(kubectl get nodes -l rol=$rol -o name)" ]; then
    echo "No node has the label rol=$rol: kubectl label node <node> rol=$rol"
    exit 1
  fi
done
# --- Recursos de los workers de JMeter
# Memoria a MiB enteros (3Gi, 2.5Gi, 3G, 1536Mi, 1536M) y CPU a milicores (2, 1.5, 500m); vacío si no se entiende
a_mi() {
  echo "$1" | awk '{ v = $0; n = v + 0
    if (v ~ /^[0-9.]+Gi$/) print int(n * 1024); else if (v ~ /^[0-9.]+G$/) print int(n * 1000000000 / 1048576)
    else if (v ~ /^[0-9.]+Mi$/) print int(n); else if (v ~ /^[0-9.]+M$/) print int(n * 1000000 / 1048576) }'
}
a_milicores() {
  echo "$1" | awk '{ v = $0; if (v ~ /^[0-9]+m$/) print v + 0; else if (v ~ /^[0-9.]+$/) print int(v * 1000) }'
}
if [ -n "$WORKER_RAM$WORKER_CPU" ] && [ "$DEFECTO" = no ]; then
  RAM_MI=1536
  if [ -n "$WORKER_RAM" ]; then
    RAM_MI=$(a_mi "$WORKER_RAM")
    [ -n "$RAM_MI" ] || { echo "Invalid --worker-ram: '$WORKER_RAM' (examples: 3Gi, 2.5Gi, 1536Mi)"; exit 1; }
    [ "$RAM_MI" -ge 768 ] || { echo "--worker-ram: minimum 768Mi (JMeter does not start properly with less)"; exit 1; }
  fi
  CPU_M=250; CPU_LIMITE=""
  if [ -n "$WORKER_CPU" ]; then
    CPU_M=$(a_milicores "$WORKER_CPU")
    [ -n "$CPU_M" ] && [ "$CPU_M" -ge 100 ] || { echo "Invalid --worker-cpu: '$WORKER_CPU' (examples: 2, 1.5, 500m; minimum 100m)"; exit 1; }
    CPU_LIMITE="${CPU_M}m"
  fi
  # Heap de Java: ~75 % del pod, dejando al menos 384 MiB fuera del heap (metaspace, hilos, red)
  XMX=$(( RAM_MI * 75 / 100 )); [ $(( RAM_MI - 384 )) -lt "$XMX" ] && XMX=$(( RAM_MI - 384 ))
  HEAP="-Xms$(( XMX / 2 ))m -Xmx${XMX}m -XX:MaxMetaspaceSize=256m"
  RAM_RESERVA="${RAM_MI}Mi"; RAM_LIMITE="${RAM_MI}Mi"; CPU_RESERVA="${CPU_M}m"
  # ¿Cabe un worker así en algún nodo de inyección? (lo libre según ./nodos.sh)
  if ! ./nodos.sh --datos | awk -v c="$CPU_M" -v m="$RAM_MI" '$3 * 1000 >= c && $5 >= m { ok = 1 } END { exit !ok }'; then
    echo "A worker with ${RAM_MI} MiB and ${CPU_M}m of CPU does not fit on any injection node:"
    ./nodos.sh
    if [ "$FORZAR" = si ]; then
      echo "Applying anyway (--forzar): the workers will stay Pending until there is room."
    else
      echo "Ask for less (--worker-ram / --worker-cpu), give the injection nodes more resources or add a node; or run again with --forzar."
      exit 1
    fi
  fi
elif [ "$DEFECTO" = no ] && kubectl -n "$NS" get deploy jmeter-worker >/dev/null 2>&1; then
  # Sin opciones: se mantienen los recursos que ya tienen los workers desplegados
  j() { kubectl -n "$NS" get deploy jmeter-worker -o jsonpath="{.spec.template.spec.containers[0].$1}"; }
  HEAP=$(j "env[?(@.name=='HEAP')].value")
  CPU_RESERVA=$(j resources.requests.cpu); RAM_RESERVA=$(j resources.requests.memory)
  RAM_LIMITE=$(j resources.limits.memory); CPU_LIMITE=$(j resources.limits.cpu)
fi
# Valores de siempre (primera vez, --worker-defecto o si no se pudieron leer)
if [ -z "$HEAP" ] || [ -z "$RAM_RESERVA" ]; then
  HEAP="-Xms512m -Xmx1g -XX:MaxMetaspaceSize=256m"
  CPU_RESERVA=250m; RAM_RESERVA=768Mi; RAM_LIMITE=1536Mi; CPU_LIMITE=""
fi

echo "Cluster: $(kubectl config current-context)"
kubectl get nodes -L rol --no-headers | awk '{print "   " $1 "  rol=" $NF}'

echo "1/3 Creating the namespace and the ConfigMaps (scenarios, scripts and Grafana)..."
kubectl apply -f 00-namespace.yaml
configmap() {  # configmap <nombre> <--from-file ...>: crea o actualiza
  nombre=$1; shift
  kubectl -n "$NS" create configmap "$nombre" "$@" --dry-run=client -o yaml | kubectl apply -f -
}
configmap jmeter-escenarios --from-file=escenarios/
configmap jmeter-scripts --from-file=ejecutar-y-evaluar.sh --from-file=backend-listener.xml
configmap grafana-datasources --from-file=grafana/datasources.yml
configmap grafana-dashboards --from-file=grafana/dashboards.yml --from-file=grafana/lab-jmeter-k8s.json
configmap parada-codigo --from-file=parada/parada.py

echo "2/3 Deploying storage, InfluxDB, Grafana, JMeter workers and the stop service (storm images: $ETIQUETA, stop service: $ETIQUETA_PARADA)..."
kubectl apply -f almacenamiento.yaml -f influxdb.yaml -f grafana.yaml
# Workers de JMeter: se crean a 0 y lanzar-prueba.sh --workers N los arranca.
# El Job de cada prueba (master) usa la misma imagen que ellos.
# Los recursos de cada worker (__HEAP__, __CPU_*__, __RAM_*__) salen de las opciones de arriba;
# sin límite de CPU se quita esa línea.
sed -e "s|__IMAGEN_JMETER__|$REGISTRO/storm-lab-jmeter:$ETIQUETA|" -e "s|__HEAP__|$HEAP|" \
    -e "s|__CPU_RESERVA__|$CPU_RESERVA|" -e "s|__RAM_RESERVA__|$RAM_RESERVA|" -e "s|__RAM_LIMITE__|$RAM_LIMITE|" \
    -e "s|__CPU_LIMITE__|$CPU_LIMITE|" -e '/cpu: *$/d' jmeter-workers.yaml | kubectl apply -f -
# Servicio de parada (botón rojo): en el nodo controller, NodePort 30082
sed "s|__IMAGEN_PARADA__|$REGISTRO/storm-parada:$ETIQUETA_PARADA|" parada.yaml | kubectl apply -f -
# Reinicia la parada para que cargue parada.py si ha cambiado (no se hace durante una prueba)
kubectl -n "$NS" rollout restart deploy/parada >/dev/null

echo "3/3 Waiting for everything to be ready..."
for d in resultados influxdb grafana parada; do
  kubectl -n "$NS" rollout status deploy/"$d" --timeout=300s
done

IP_CONTROLLER=$(kubectl get nodes -l rol=controller -o jsonpath='{.items[0].status.addresses[?(@.type=="InternalIP")].address}')
echo
echo "Cluster 1 ready:"
echo "  Grafana: http://$IP_CONTROLLER:30000/d/lab-jmeter-k8s  (admin / admin)"
echo "  Stop:    http://$IP_CONTROLLER:30082/estado  (POST /parar; red button in Grafana)"
echo "  Each JMeter worker: requests ${CPU_RESERVA} CPU and ${RAM_RESERVA}; limit ${RAM_LIMITE}${CPU_LIMITE:+ and $CPU_LIMITE CPU}; Java $HEAP"
echo "  (to change it: ./dimensionar.sh suggests values and ./desplegar.sh --worker-ram ... --worker-cpu ... applies them)"
echo "Next: ./cargar-plan.sh <plan.jmx> and ./lanzar-prueba.sh <scenario> externo --workers 1"
