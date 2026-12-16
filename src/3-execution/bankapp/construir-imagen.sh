#!/bin/sh
# Builds the "bankapp" Docker image from the code in src/1-input/java-app-mock.
# Usage, from src/3-execution/bankapp:  ./construir-imagen.sh [branch]
#
# The code is taken from a Git branch without switching branches or copying anything:
# origin/develop by default. To test another version: ./construir-imagen.sh origin/feature/java-app
set -e
cd "$(dirname "$0")"
RAMA="${1:-origin/develop}"
CODIGO=src/1-input/java-app-mock

git fetch -q origin
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
git -C "$(git rev-parse --show-toplevel)" archive "$RAMA" "$CODIGO" | tar -x -C "$TMP"

echo "Building the bankapp image with the code from $RAMA ($(git log -1 --format='%h, %ad' --date=short "$RAMA"))..."
docker build -q -t bankapp:latest -f Dockerfile "$TMP/$CODIGO" >/dev/null
echo "bankapp image ready. Deploy it as the target app with:"
echo "  ../k8s/desplegar-objetivo.sh --imagen bankapp:latest --salud /actuator/health/readiness"
