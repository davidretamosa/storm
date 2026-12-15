#!/bin/sh
# Carga en el laboratorio el plan .jmx entregado por 2-processing (el grupo de IA) para
# inyectarlo contra la app de PC A (la bankapp, ../pc-a).
# Uso, en pcb desde lab-distribuido/cluster-bc:  ./cargar-plan.sh <fichero.jmx>
# Después: ./lanzar-prueba.sh <escenario> externo [--workers N]
#
# El plan debe apuntar a la app con ${__P(host,...)} y ${__P(port,...)} (como los que genera
# 2-processing): el laboratorio le pasa host=192.168.10.1 y port=30081 (PC A). Si no envía métricas a InfluxDB, se le
# añade el Backend Listener al ejecutarlo (ver ejecutar-y-evaluar.sh).
set -e
PLAN="${1:?Usage: ./cargar-plan.sh <file.jmx>}"
[ -s "$PLAN" ] || { echo "File '$PLAN' does not exist"; exit 1; }
# Ruta absoluta antes del cd, para poder llamar al script desde cualquier carpeta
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
