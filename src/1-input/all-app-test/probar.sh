#!/bin/bash
# Prueba una app con el STORM que haya en tu rama: genera el plan, levanta el laboratorio y lanza JMeter 2 minutos.
# Uso, desde la carpeta all-app-test y con el venv activado:
#   ./probar.sh petclinic|event|hotel|ecommerce|emp|taskmanager
BASE="$(cd "$(dirname "$0")" && pwd)"
PROC="$BASE/../../2-processing"

first_jar() { ls "$1"/target/*.jar 2>/dev/null | grep -v '\.original$' | head -1; }

case "$1" in
  petclinic)   JAR=$(first_jar "$BASE/spring-petclinic-rest"); LAB="$BASE/lab-petclinic";   PORT=9966 ;;
  event)       JAR=$(first_jar "$BASE/event");                 LAB="$BASE/lab-event";       PORT=8080 ;;
  hotel)       JAR=$(first_jar "$BASE/hotel");                 LAB="$BASE/lab-hotel";       PORT=8080 ;;
  ecommerce)   JAR=$(first_jar "$BASE/ecommerce");             LAB="$BASE/lab-ecommerce";   PORT=8080 ;;
  emp)         JAR=$(first_jar "$BASE/emp");                   LAB="$BASE/lab-emp";         PORT=8080 ;;
  taskmanager) JAR=$(first_jar "$BASE/taskmanager");           LAB="$BASE/lab-taskmanager"; PORT=8080 ;;
  *) echo "Uso: ./probar.sh petclinic|event|hotel|ecommerce|emp|taskmanager"; exit 1 ;;
esac
[ -n "$JAR" ] || { echo "No encuentro el .jar de $1: ¿has compilado la app (carpeta target/)?"; exit 1; }
echo "Jar: $JAR"

echo "== 1. Apagando laboratorios abiertos"
for d in "$BASE"/lab-*/; do
  [ -f "$d/docker-compose.yml" ] && (cd "$d" && docker compose down >/dev/null 2>&1)
done

# Si el laboratorio de esta app no existe, se crea copiando el de Hotel
if [ ! -d "$LAB" ]; then
  echo "== Creando $(basename "$LAB") a partir de lab-hotel"
  cp -R "$BASE/lab-hotel" "$LAB"
  rm -f "$LAB"/resultados/* "$LAB"/jmeter/plan.jmx "$LAB"/jmeter/jmeter.log
fi
# La app que se levanta es siempre la última compilada
cp "$JAR" "$LAB/app/app.jar" || { echo "No puedo copiar el jar en $LAB/app"; exit 1; }

echo "== 2. Generando el plan con STORM"
(cd "$PROC" && python main.py --jar "$JAR" --host app --port "$PORT" --output "$LAB/jmeter/plan.jmx") || { echo "main.py ha fallado"; exit 1; }

echo "== 3. Levantando la app (datos limpios)"
cd "$LAB" || exit 1
docker compose up -d --build >/dev/null 2>&1
for i in $(seq 1 60); do
  code=$(curl -s -o /dev/null -w "%{http_code}" --max-time 2 "http://localhost:$PORT/")
  [ "$code" != "000" ] && break
  sleep 2
done
sleep 5

echo "== 4. Lanzando JMeter (2 minutos)"
docker compose --profile test run --rm jmeter -n -t /test/plan.jmx -l /resultados/resultados.jtl -f -Jvusers=10 -Jrampup=10 -Jduration=120 -Jloops=-1 2>&1 | grep "summary =" | tail -1

echo "== 5. Resultado por petición"
awk -F, 'NR>1 {k=$3" "$4; n[k]++; if($8!="true") e[k]++} END{for(k in n) printf "%-60s errores %s de %s\n", k, e[k]+0, n[k]}' resultados/resultados.jtl | sort
