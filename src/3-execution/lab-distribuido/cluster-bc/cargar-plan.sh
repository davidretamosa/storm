#!/bin/sh
# Loads into the lab the .jmx plan delivered by 2-processing (the AI group) to
# inject it against the PC A app (the bankapp, ../pc-a).
# Usage, on pcb from lab-distribuido/cluster-bc:  ./cargar-plan.sh <file.jmx>
# Then: ./lanzar-prueba.sh <scenario> externo [--workers N]
#
# The plan must point to the app with ${__P(host,...)} and ${__P(port,...)} (like the ones
# 2-processing generates): the lab passes it host=192.168.10.1 and port=30081 (PC A). If it does not send metrics to InfluxDB,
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
grep -q '__P(host' "$PLAN" || echo "Warning: the plan does not use \${__P(host,...)}: it will target the app written inside it, not the one on PC A."

mkdir -p planes
cp "$PLAN" planes/storm.jmx
kubectl -n "$NS" create configmap jmeter-plan-storm --from-file=plan.jmx=planes/storm.jmx \
  --dry-run=client -o yaml | kubectl apply -f - >/dev/null
echo "Plan loaded: $PLAN -> cluster-bc/planes/storm.jmx"
echo "Run it with: ./lanzar-prueba.sh <scenario> externo [--workers N]"
