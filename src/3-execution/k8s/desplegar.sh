#!/bin/sh
# Deploys the lab on the active Kubernetes cluster (kubectl config current-context):
# Docker Desktop's (one node) or a kind one with several nodes (see kind/cluster.yaml).
# Usage, from src/3-execution/k8s:  ./desplegar.sh
# It can be repeated: it only applies the changes (e.g. a new plan.jmx).
# It sets up the lab (JMeter, InfluxDB, Prometheus, Grafana and the test app), not the app
# that is going to be tested: that one is deployed separately with ./desplegar-objetivo.sh.
#
# The lab's own images (lab-app, lab-jmeter):
#   by default    they are built on this machine
#   REGISTRO=ghcr.io/davidretamosa ./desplegar.sh
#                 nothing is built: the cluster pulls them from the registry, where
#                 GitHub Actions publishes them (.github/workflows/imagenes.yml). This is what a
#                 cloud cluster needs. ETIQUETA (tag) picks the version (default latest = develop).
set -e
cd "$(dirname "$0")"
LAB=../lab-jmeter
NS=lab-jmeter
REGISTRO="${REGISTRO%/}"
ETIQUETA="${ETIQUETA:-latest}"

# kubectl apply of a file; with REGISTRO, it first swaps the local images for the registry
# ones and lets Kubernetes pull them (imagePullPolicy Always: latest changes content)
aplicar() {
  if [ -n "$REGISTRO" ]; then
    sed -e "s|image: lab-app:latest|image: $REGISTRO/storm-lab-app:$ETIQUETA|" \
        -e "s|image: lab-jmeter:latest|image: $REGISTRO/storm-lab-jmeter:$ETIQUETA|" \
        -e "s|image: lab-parada:latest|image: $REGISTRO/storm-parada:$ETIQUETA|" \
        -e "s|imagePullPolicy: Never|imagePullPolicy: Always|" "$1" | kubectl apply -f -
  else
    kubectl apply -f "$1"
  fi
}

# In kind each node is a container with its own image store: the images built here
# must be copied to them (kind load). Docker Desktop, instead, uses Docker's directly.
CONTEXTO=$(kubectl config current-context)
case "$CONTEXTO" in
  kind-*) KIND_CLUSTER=${CONTEXTO#kind-}; PUERTO=4 ;;   # ports 400xx (kind/cluster.yaml)
  *)      KIND_CLUSTER="";                PUERTO=3 ;;   # ports 300xx (NodePort)
esac
echo "Cluster: $CONTEXTO ($(kubectl get nodes --no-headers | wc -l | tr -d ' ') nodes)"
cargar_en_kind() {  # cargar_en_kind <image>...: copies the images to the kind nodes
  [ -n "$KIND_CLUSTER" ] || return 0
  command -v kind >/dev/null || { echo "kind is missing from the PATH (winget install Kubernetes.kind)"; exit 1; }
  echo "   copying to the kind nodes: $*"
  kind load docker-image "$@" --name "$KIND_CLUSTER" >/dev/null
}

if [ -n "$REGISTRO" ]; then
  echo "1/4 Images from the registry $REGISTRO (tag $ETIQUETA): nothing is built."
else
  echo "1/4 Building the local images (lab-app and lab-jmeter)..."
  docker build -q -t lab-app "$LAB/app" >/dev/null
  # The JMeter image does not change and building it means downloading JMeter (~90 MB):
  # it is only built if missing. To force it: docker rmi lab-jmeter
  if ! docker image inspect lab-jmeter:latest >/dev/null 2>&1; then
    echo "   (downloading JMeter, only the first time: a few minutes)"
    docker build -q -t lab-jmeter "$LAB/jmeter" >/dev/null
  fi
  docker build -q -t lab-parada parada >/dev/null
  cargar_en_kind lab-app:latest lab-jmeter:latest lab-parada:latest
fi

echo "2/4 Creating the namespace and the ConfigMaps (plan.jmx and Grafana)..."
kubectl apply -f 00-namespace.yaml
configmap() {  # configmap <name> <--from-file ...>: creates or updates
  nombre=$1; shift
  kubectl -n "$NS" create configmap "$nombre" "$@" --dry-run=client -o yaml | kubectl apply -f -
}
configmap jmeter-plan --from-file=plan.jmx="$LAB/jmeter/plan.jmx"
configmap jmeter-escenarios --from-file=escenarios/
configmap jmeter-scripts --from-file=ejecutar-y-evaluar.sh --from-file=backend-listener.xml
configmap grafana-datasources --from-file="$LAB/grafana/provisioning/datasources/datasources.yml"
configmap grafana-dashboards \
  --from-file="$LAB/grafana/provisioning/dashboards/dashboards.yml" \
  --from-file=grafana/lab-jmeter-k8s.json

echo "3/4 Deploying volumes, app, InfluxDB, Prometheus and Grafana..."
kubectl apply -f almacenamiento.yaml
aplicar app.yaml
kubectl apply -f influxdb.yaml -f prometheus.yaml -f grafana.yaml
kubectl -n "$NS" rollout restart deploy/prometheus
# JMeter workers for distributed tests: they are created at 0 and lanzar-prueba.sh --workers N
# starts them. Each test's Job (master) uses the same image as them.
aplicar jmeter-workers.yaml
aplicar parada.yaml
DESPLIEGUES="resultados app influxdb prometheus grafana parada"

echo "4/4 Waiting for everything to be ready..."
for d in $DESPLIEGUES; do
  kubectl -n "$NS" rollout status deploy/"$d" --timeout=180s
done

echo
echo "Lab ready:"
echo "  Test app:      http://localhost:${PUERTO}0080/hello"
echo "  Grafana:       http://localhost:${PUERTO}0000/d/lab-jmeter-k8s  (admin / admin)"
echo "  Prometheus:    http://localhost:${PUERTO}0090"
echo "  Stop service:  http://localhost:${PUERTO}0082/estado  (POST /parar)"
if kubectl -n "$NS" get deploy objetivo >/dev/null 2>&1; then
  echo "  Target app:    http://localhost:${PUERTO}0081  ($(kubectl -n "$NS" get deploy objetivo -o jsonpath='{.spec.template.spec.containers[0].image}'))"
else
  echo "The app to test is missing: ./desplegar-objetivo.sh --imagen <image> | --jar <file.jar> [--puerto N]"
fi
echo "Launch a test: ./lanzar-prueba.sh <scenario> [app|storm] [--workers N]"
