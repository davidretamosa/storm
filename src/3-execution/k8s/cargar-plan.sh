#!/bin/sh
# Loads into the lab the .jmx plan delivered by 2-processing (the AI group) to
# inject it against the target app (the one deployed with desplegar-objetivo.sh).
# Usage, from src/3-execution/k8s:  ./cargar-plan.sh <file.jmx>
# Then: ./lanzar-prueba.sh <scenario> storm
#
# The plan must point to the app with ${__P(host,...)} and ${__P(port,...)} (like the ones
# 2-processing generates): the lab passes it host=objetivo and the app's port. If it does not send metrics to InfluxDB,
# the Backend Listener is added when it runs (see ejecutar-y-evaluar.sh).
set -e
PLAN="${1:?Usage: ./cargar-plan.sh <file.jmx>}"
[ -s "$PLAN" ] || { echo "File '$PLAN' does not exist"; exit 1; }
# Absolute path before the cd, so the script can be called from any folder
PLAN="$(cd "$(dirname "$PLAN")" && pwd)/$(basename "$PLAN")"
cd "$(dirname "$0")"
export MSYS_NO_PATHCONV=1
NS=lab-jmeter

grep -q "<jmeterTestPlan" "$PLAN" || { echo "'$PLAN' does not look like a JMeter plan (.jmx)"; exit 1; }
grep -q '__P(host' "$PLAN" || echo "Warning: the plan does not use \${__P(host,...)}: it will hit the app written inside it, not the lab's target app."

mkdir -p planes
cp "$PLAN" planes/storm.jmx
kubectl -n "$NS" create configmap jmeter-plan-storm --from-file=plan.jmx=planes/storm.jmx \
  --dry-run=client -o yaml | kubectl apply -f - >/dev/null
echo "Plan loaded: $PLAN -> k8s/planes/storm.jmx"
echo "Launch it with: ./lanzar-prueba.sh <scenario> storm"
