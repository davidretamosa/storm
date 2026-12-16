#!/bin/sh
# PC A of the distributed lab (Windows, Docker Desktop Kubernetes): deploys the app that is
# being tested (the bankapp) and Prometheus. JMeter, InfluxDB and Grafana are in cluster 1
# (pcb and pcc, ../cluster-bc) and reach here through the lab network:
#   bankapp     http://192.168.10.1:30081   (JMeter hits it)
#   Prometheus  http://192.168.10.1:30090   (Grafana datasource)
# Those two ports must be opened in the Windows firewall (see README).
#
# Usage, on PC A (Git Bash) from lab-distribuido/pc-a:
#   ./desplegar.sh [--imagen <image>] [--puerto N] [--salud /path] [--cpu C] [--replicas N]
#   no options    the bankapp: ghcr.io/davidretamosa/storm-bankapp:<ETIQUETA>, port 8080,
#                 ready when /actuator/health/readiness answers 200, 1 replica with 1 CPU
#   --imagen      another app (any language); --puerto and --salud, its own
#   --cpu         CPU of EACH replica (1, 0.5, 500m...): it is reserved and is its maximum. Default 1
#   --replicas    how many fixed replicas (pods) the app has. Default 1
#                 In total the app can use replicas × CPU (and replicas × 2 GiB of memory,
#                 the objetivo.yaml limit): ../cluster-bc/dimensionar.sh reads it from Prometheus.
# bankapp version: ETIQUETA=sha-xxxxxxx ./desplegar.sh (default sha-d1f458f = develop of 13/11/2026).
# For the demo without internet: pinned version and images already pulled (imagePullPolicy IfNotPresent).
#
# Inside Kubernetes the app is called "objetivo" (objetivo.yaml) in the lab-jmeter namespace:
# the Grafana dashboard looks for the CPU and memory of the objetivo-* pods in that namespace.
set -e
cd "$(dirname "$0")"
export MSYS_NO_PATHCONV=1   # Git Bash: do not convert paths like /actuator/... to Windows paths
NS=lab-jmeter
ETIQUETA="${ETIQUETA:-sha-d1f458f}"

IMAGEN=""; PUERTO=8080; SALUD=/actuator/health/readiness; CPU=1; REPLICAS=1
while [ $# -gt 0 ]; do
  case "$1" in
    --imagen) IMAGEN="${2:?Missing image}"; SALUD=""; shift 2 ;;
    --puerto) PUERTO="${2:?Missing port}"; shift 2 ;;
    --salud)  SALUD="${2:?Missing path}"; shift 2 ;;
    --cpu)    CPU="${2:?Missing CPU (1, 0.5, 500m...)}"; shift 2 ;;
    --replicas) REPLICAS="${2:?Missing number of replicas}"; shift 2 ;;
    *) echo "Unknown option: $1 (see the top of this script)"; exit 1 ;;
  esac
done
[ -n "$IMAGEN" ] || IMAGEN=ghcr.io/davidretamosa/storm-bankapp:$ETIQUETA
case "$PUERTO" in ''|*[!0-9]*) echo "--puerto needs a number"; exit 1 ;; esac
case "$REPLICAS" in ''|*[!0-9]*|0) echo "--replicas needs a number (1 or more)"; exit 1 ;; esac
case "$CPU" in *[!0-9.m]*|''|.*) echo "--cpu needs a CPU amount: 1, 0.5, 500m..."; exit 1 ;; esac
case "$SALUD" in ''|/*) ;; *) SALUD="/$SALUD" ;; esac
case "${IMAGEN##*/}" in *:*) ;; *) IMAGEN="$IMAGEN:latest" ;; esac
case "$IMAGEN" in *:latest) echo "Warning: $IMAGEN. For the demo, pin a version (ETIQUETA=sha-xxxxxxx)." ;; esac

# It must be PC A's Docker Desktop Kubernetes, not cluster 1
CONTEXTO=$(kubectl config current-context)
[ "$CONTEXTO" = docker-desktop ] || echo "Warning: the kubectl context is '$CONTEXTO', not docker-desktop."

echo "1/3 Namespace, storage and Prometheus (NodePort 30090)..."
kubectl apply -f 00-namespace.yaml -f almacenamiento.yaml -f prometheus.yaml >/dev/null

# The "ready" check: HTTP path if given, otherwise it is enough for the port to respond
if [ -n "$SALUD" ]; then
  SONDA="httpGet: { path: \"$SALUD\", port: $PUERTO }"; LISTA="$SALUD responds"
else
  SONDA="tcpSocket: { port: $PUERTO }"; LISTA="it accepts connections"
fi
echo "2/3 App: $IMAGEN (port $PUERTO, NodePort 30081, ready when $LISTA)"
echo "    $REPLICAS replica(s) with $CPU CPU and up to 2 GiB each..."
# Do the replicas fit in Docker Desktop's memory? (each one can reach 2 GiB; Prometheus
# and Kubernetes also take up space): it only warns, Kubernetes starts them anyway
MEM_NODO=$(kubectl get nodes -o jsonpath='{.items[0].status.allocatable.memory}' |
  awk '{ n = $1 + 0; if ($1 ~ /Ki$/) n /= 1048576; else if ($1 ~ /Mi$/) n /= 1024; else if ($1 ~ /Gi$/) n += 0; else n /= 1073741824; printf "%.1f", n }')
awk -v r="$REPLICAS" -v m="$MEM_NODO" 'BEGIN { if (r * 2 + 1 > m) printf "    Warning: %d replicas can reach %d GiB and Docker Desktop has %.1f GiB: under load some could run out of memory.\n", r, r * 2, m }'
sed -e "s|__IMAGEN__|$IMAGEN|" -e "s|__POLITICA__|IfNotPresent|" -e "s|__PUERTO__|$PUERTO|g" \
    -e "s|__SONDA__|$SONDA|" -e "s|__REPLICAS__|$REPLICAS|" -e "s|__CPU__|$CPU|g" objetivo.yaml | kubectl apply -f - >/dev/null
# If it already existed with the same image and tag, it is restarted to start from scratch every time
kubectl -n "$NS" rollout restart deploy/objetivo >/dev/null

echo "3/3 Waiting for the app and Prometheus to be ready..."
kubectl -n "$NS" rollout status deploy/prometheus --timeout=180s >/dev/null
if ! kubectl -n "$NS" rollout status deploy/objetivo --timeout=300s >/dev/null; then
  echo "The app never became ready. Check:"
  echo "  kubectl -n $NS describe pod -l app=objetivo   (events: is the image there?)"
  echo "  kubectl -n $NS logs deploy/objetivo           (does it start? which port does it listen on?)"
  exit 1
fi
echo
echo "PC A ready:"
echo "  App:        http://192.168.10.1:30081  ($IMAGEN)"
echo "  Prometheus: http://192.168.10.1:30090"
