#!/bin/sh
# Deploys the target application in the lab: the app that is going to be tested.
# It works for any app: its image (in any language) or its .jar is enough.
#
# Usage, from src/3-execution/k8s (with the lab already set up: ./desplegar.sh):
#   ./desplegar-objetivo.sh --imagen <image> [--puerto N] [--salud /path]
#   ./desplegar-objetivo.sh --jar <file.jar> [--puerto N] [--salud /path] [--java N]
#
#   --imagen  (image) the app image: from a registry (registry.company.com/app:1.0) or built on
#             this machine (docker images). Any language.
#   --jar     executable .jar (java -jar): it is put into a Java image (../objetivo/Dockerfile)
#   --puerto  (port) port the app listens on (default 8080)
#   --salud   (health) HTTP path that answers 200 when the app is ready (e.g. /actuator/health/readiness
#             in Spring Boot). Without it, it is enough for the port to accept connections.
#   --java    Java version for --jar (default 21)
#
# Example, the project's bankapp:
#   ./desplegar-objetivo.sh --imagen ghcr.io/davidretamosa/storm-bankapp --salud /actuator/health/readiness
#
# Inside the cluster the app is always called "objetivo" (target, objetivo.yaml) and is tested with
# ./lanzar-prueba.sh <scenario> storm. Running it again replaces the previous app.
set -e
cd "$(dirname "$0")"
export MSYS_NO_PATHCONV=1   # Git Bash: do not convert paths like /actuator/... to Windows paths
NS=lab-jmeter

IMAGEN=""; JAR=""; PUERTO=8080; SALUD=""; JAVA=21
while [ $# -gt 0 ]; do
  case "$1" in
    --imagen) IMAGEN="${2:?The image is missing}"; shift 2 ;;
    --jar)    JAR="${2:?The .jar file is missing}"; shift 2 ;;
    --puerto) PUERTO="${2:?The port is missing}"; shift 2 ;;
    --salud)  SALUD="${2:?The path is missing}"; shift 2 ;;
    --java)   JAVA="${2:?The Java version is missing}"; shift 2 ;;
    *) echo "Unknown option: $1 (see the beginning of this script)"; exit 1 ;;
  esac
done
if [ -z "$IMAGEN$JAR" ] || { [ -n "$IMAGEN" ] && [ -n "$JAR" ]; }; then
  echo "Give the app with --imagen <image> or with --jar <file.jar> (only one of the two)."
  exit 1
fi
case "$PUERTO" in ''|*[!0-9]*) echo "--puerto needs a number"; exit 1 ;; esac
case "$SALUD" in ''|/*) ;; *) SALUD="/$SALUD" ;; esac
kubectl get namespace "$NS" >/dev/null 2>&1 || { echo "Set up the lab first: ./desplegar.sh"; exit 1; }

# In kind each node has its own image store: images from this machine must be copied to them
CONTEXTO=$(kubectl config current-context)
KIND_CLUSTER=""; case "$CONTEXTO" in kind-*) KIND_CLUSTER=${CONTEXTO#kind-} ;; esac

# 1. The image
if [ -n "$JAR" ]; then
  [ -s "$JAR" ] || { echo "File '$JAR' does not exist"; exit 1; }
  IMAGEN=storm-objetivo:latest
  echo "1/3 Building a Java $JAVA image with $(basename "$JAR")..."
  # Temporary folder with a relative path (in Git Bash, Docker does not understand paths like /tmp/...)
  TMP=$(mktemp -d ../objetivo/.construir-XXXXXX); trap 'rm -rf "$TMP"' EXIT
  cp "$JAR" "$TMP/app.jar"
  docker build -q --build-arg JAVA="$JAVA" -t "$IMAGEN" -f ../objetivo/Dockerfile "$TMP" >/dev/null
else
  echo "1/3 Image: $IMAGEN"
fi
if docker image inspect "$IMAGEN" >/dev/null 2>&1; then
  # It is on this machine (built here): the cluster does not download it from anywhere
  POLITICA=IfNotPresent
  if [ -n "$KIND_CLUSTER" ]; then
    command -v kind >/dev/null || { echo "kind is missing from the PATH (winget install Kubernetes.kind)"; exit 1; }
    echo "   copying it to the kind nodes..."
    kind load docker-image "$IMAGEN" --name "$KIND_CLUSTER" >/dev/null
  fi
else
  # It comes from a registry: without a tag or with :latest its content changes, so it is always pulled
  case "${IMAGEN##*/}" in *:*) ;; *) IMAGEN="$IMAGEN:latest" ;; esac
  case "$IMAGEN" in *:latest) POLITICA=Always ;; *) POLITICA=IfNotPresent ;; esac
fi

# 2. The "ready" check: HTTP path if given, otherwise it is enough for the port to respond
if [ -n "$SALUD" ]; then
  SONDA="httpGet: { path: \"$SALUD\", port: $PUERTO }"
else
  SONDA="tcpSocket: { port: $PUERTO }"
fi

# The bankapp from before objetivo.yaml uses the same port (30081): it is removed if still there
if kubectl -n "$NS" get deploy bankapp >/dev/null 2>&1; then
  echo "   removing the old 'bankapp' deployment (the app is now called 'objetivo')"
  kubectl -n "$NS" delete deploy/bankapp svc/bankapp --ignore-not-found >/dev/null
fi

if [ -n "$SALUD" ]; then LISTA="it answers $SALUD"; else LISTA="it accepts connections"; fi
echo "2/3 Deploying the app (port $PUERTO, ready when $LISTA)..."
sed -e "s|__IMAGEN__|$IMAGEN|" -e "s|__POLITICA__|$POLITICA|" -e "s|__PUERTO__|$PUERTO|g" \
    -e "s|__SONDA__|$SONDA|" objetivo.yaml | kubectl apply -f - >/dev/null
# If it already existed with the same image and tag, it is restarted so it uses the current version
kubectl -n "$NS" rollout restart deploy/objetivo >/dev/null

echo "3/3 Waiting for the app to be ready..."
if ! kubectl -n "$NS" rollout status deploy/objetivo --timeout=300s >/dev/null; then
  echo "The app did not become ready. Check:"
  echo "  kubectl -n $NS describe pod -l app=objetivo   (events: is the image being pulled?)"
  echo "  kubectl -n $NS logs deploy/objetivo           (does it start? which port does it listen on?)"
  exit 1
fi
case "$KIND_CLUSTER" in '') URL=http://localhost:30081 ;; *) URL=http://localhost:40081 ;; esac
echo "Target app ready: $IMAGEN, port $PUERTO (from the machine: $URL)"
echo "Next: ./cargar-plan.sh <plan.jmx> and ./lanzar-prueba.sh <scenario> storm"
