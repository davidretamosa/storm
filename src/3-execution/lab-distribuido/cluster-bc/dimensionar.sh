#!/bin/sh
# Calcula cuánta inyección hace falta para saturar la app y PROPONE cómo repartirla en workers.
# No cambia nada: los recursos se eligen después con ./desplegar.sh --worker-ram/--worker-cpu y
# el número de workers con ./lanzar-prueba.sh --workers N.
#
# Uso, en pcb desde lab-distribuido/cluster-bc (con el plan ya cargado: ./cargar-plan.sh):
#   ./dimensionar.sh [--prometheus URL] [--contenedor NOMBRE] [--namespace-app NS] [--selector S]
#                    [--margen PORCENTAJE] [--host IP] [--puerto N]
#   --prometheus     Prometheus que mide la app            (por defecto http://192.168.10.1:30090, PC A)
#   --contenedor     nombre de la app en Kubernetes        (por defecto objetivo): se busca el
#                    contenedor con ese nombre y, si Prometheus no lo distingue (Docker Desktop
#                    solo da métricas por pod), los pods que empiezan por ese nombre
#   --namespace-app  namespace de la app                   (por defecto lab-jmeter)
#   --selector       etiquetas de Prometheus de la app, tal cual, si lo anterior no sirve
#                    (ejemplo: --selector 'namespace="banca",pod=~"api-.*",container=""')
#   --margen         margen sobre lo calculado, en %       (por defecto 30)
#   --host/--puerto  dónde está la app, como en lanzar-prueba.sh
#
# Qué hace:
#   1. Nodos de inyección: lo libre en cada nodo con rol=worker (./nodos.sh).
#   2. La app: sus recursos (límites del contenedor o, si no tiene, los de la máquina) según
#      Prometheus (métricas de cAdvisor); solo cuenta las réplicas vivas. La pausa media de cada
#      usuario entre peticiones se lee del plan cargado (think_time_ms, las pausas que 2-processing
#      sacó de los logs). Después, una prueba pequeña (escenarios/calibracion, 1 worker, ~2 min):
#      5 usuarios con pausas muy cortas, para medir cuánto gastan la app y JMeter por petición/s, y
#      300 con las pausas reales, para medir cuánta memoria gasta JMeter por usuario.
#      Con eso: capacidad estimada de la app, usuarios (con las pausas reales, como en las pruebas
#      de verdad) para llegar a ella e inyección necesaria.
#   La salida está en inglés.
#   3. Opciones: si cabe, varias formas de repartirla (1 worker grande, varios pequeños...) con lo
#      que ocuparía y dejaría libre en cada nodo; si no cabe, cuánto falta y qué hacer (ampliar las
#      VMs, añadir un nodo o probar igualmente hasta donde llegue).
# Es una ESTIMACIÓN: con poca carga cada petición suele costar menos que cerca del límite, por eso
# el margen. El resultado se guarda también en resultados/<prueba de calibración>/dimensionado.txt.
set -e
cd "$(dirname "$0")"
export MSYS_NO_PATHCONV=1
NS=lab-jmeter
PROM=http://192.168.10.1:30090
CONTENEDOR=objetivo
NS_APP=lab-jmeter
MARGEN=30
OPC_APP=""
SEL=""
while [ $# -gt 0 ]; do
  case "$1" in
    --prometheus)    PROM="${2:?}"; shift 2 ;;
    --contenedor)    CONTENEDOR="${2:?}"; shift 2 ;;
    --namespace-app) NS_APP="${2:?}"; shift 2 ;;
    --selector)      SEL="${2:?}"; shift 2 ;;
    --margen)        MARGEN="${2:?}"; shift 2 ;;
    --host|--puerto) OPC_APP="$OPC_APP $1 ${2:?}"; shift 2 ;;
    *) echo "Unknown option: $1 (see the header of dimensionar.sh)"; exit 1 ;;
  esac
done
MARGEN="${MARGEN%\%}"
case "$MARGEN" in ''|*[!0-9]*) echo "--margen needs a number (for example 30)"; exit 1 ;; esac

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

# --- Prometheus: valor de una consulta que devuelve un solo número (vacío si no hay datos)
prom() {  # prom <consulta> [momento en segundos epoch]
  if [ -n "$2" ]; then
    curl -s -m 10 -G "$PROM/api/v1/query" --data-urlencode "query=$1" --data-urlencode "time=$2"
  else
    curl -s -m 10 -G "$PROM/api/v1/query" --data-urlencode "query=$1"
  fi | sed -n 's/.*"value":\[[^,]*,"\([^"]*\)"\].*/\1/p' | grep -v -i nan | head -1
}

# ============================================================ 1. NODOS DE INYECCIÓN
./nodos.sh
./nodos.sh --datos > "$TMP/nodos"
echo

# ============================================================ 2. QUÉ HACE FALTA PARA SATURAR LA APP
echo "=== WHAT IT TAKES TO SATURATE THE APP ==="
if ! curl -s -m 5 -o /dev/null "$PROM/-/ready"; then
  echo "Cannot reach Prometheus at $PROM (is PC A on? firewall?). Change the URL with --prometheus."
  exit 1
fi
# Réplicas VIVAS: Prometheus sigue devolviendo un rato las series de pods que ya no existen (por
# ejemplo, los viejos tras volver a desplegar la app), así que solo cuentan los pods que han gastado
# algo de CPU en el último minuto (una app arrancada siempre gasta algo). VIVO() filtra cualquier
# consulta a esos pods.
VIVO() { echo "($1 and on(pod) (rate(container_cpu_usage_seconds_total{$2}[1m]) > 0))"; }
vivos() { prom "count($(VIVO "container_memory_working_set_bytes{$1}" "$1"))"; }
# Etiquetas de la app en Prometheus (cAdvisor). Primero el contenedor por su nombre; si no hay
# (Docker Desktop no distingue contenedores, solo pods: container=""), los pods que empiezan por ese nombre.
if [ -n "$SEL" ]; then
  PODS_APP=$(vivos "$SEL")
else
  for S in "namespace=\"$NS_APP\",container=\"$CONTENEDOR\"" \
           "namespace=\"$NS_APP\",pod=~\"$CONTENEDOR-.*\",container=\"\""; do
    PODS_APP=$(vivos "$S")
    [ -n "$PODS_APP" ] && { SEL="$S"; break; }
  done
fi
if [ -z "$PODS_APP" ]; then
  echo "Prometheus ($PROM) has no metrics for the app '$CONTENEDOR' in the namespace '$NS_APP'."
  echo "Pods it does see in that namespace:"
  curl -s -m 10 -G "$PROM/api/v1/query" --data-urlencode "query=count by (pod, container) (container_memory_working_set_bytes{namespace=\"$NS_APP\"})" |
    grep -o '"pod":"[^"]*"\|"container":"[^"]*"' | paste - - | sed 's/^/  /' | sort -u
  echo "Point to the app with --contenedor <name> / --namespace-app <ns>, or with --selector."
  exit 1
fi
# Recursos de la app: límite del contenedor (por réplica) o, si no tiene, los de la máquina
CUOTA=$(prom "max($(VIVO "container_spec_cpu_quota{$SEL}" "$SEL"))")
PERIODO=$(prom "max($(VIVO "container_spec_cpu_period{$SEL}" "$SEL"))")
if [ -n "$CUOTA" ] && [ -n "$PERIODO" ] && awk -v q="$CUOTA" 'BEGIN { exit !(q > 0) }'; then
  CPU_APP=$(awk -v q="$CUOTA" -v p="$PERIODO" -v n="$PODS_APP" 'BEGIN { printf "%.2f", q / p * n }')
  ORIGEN_CPU="container limit"
else
  CPU_APP=$(prom "max(machine_cpu_cores)")
  ORIGEN_CPU="no limit: the cores of its machine"
fi
MEM_LIM=$(prom "max($(VIVO "container_spec_memory_limit_bytes{$SEL}" "$SEL"))")
if [ -n "$MEM_LIM" ] && awk -v m="$MEM_LIM" 'BEGIN { exit !(m > 0) }'; then
  MEM_APP=$(awk -v m="$MEM_LIM" -v n="$PODS_APP" 'BEGIN { printf "%d", m * n / 1048576 }')
  ORIGEN_MEM="container limit"
else
  MEM_APP=$(prom "max(machine_memory_bytes)" | awk '{ printf "%d", $1 / 1048576 }')
  ORIGEN_MEM="no limit: the memory of its machine"
fi
[ -n "$CPU_APP" ] && [ -n "$MEM_APP" ] || { echo "Prometheus does not give the app's resources (machine_cpu_cores / machine_memory_bytes)."; exit 1; }
MEM_APP_GB=$(awk -v m="$MEM_APP" 'BEGIN { printf "%.1f", m / 1024 }')
if [ "$ORIGEN_CPU" = "$ORIGEN_MEM" ]; then
  echo "App ($CONTENEDOR, $PODS_APP replica(s)): $CPU_APP CPU and $MEM_APP_GB GB ($ORIGEN_CPU)"
else
  echo "App ($CONTENEDOR, $PODS_APP replica(s)): $CPU_APP CPU ($ORIGEN_CPU) and $MEM_APP_GB GB ($ORIGEN_MEM)"
fi

# Consumo de la app en reposo, antes de la prueba
APP_CPU_REPOSO=$(prom "sum(rate(container_cpu_usage_seconds_total{$SEL}[1m]))"); APP_CPU_REPOSO=${APP_CPU_REPOSO:-0}
APP_MEM_REPOSO=$(prom "sum($(VIVO "container_memory_working_set_bytes{$SEL}" "$SEL"))" | awk '{ printf "%d", $1 / 1048576 }')

# --- Prueba de calibración: 1 worker (con los recursos que tenga ahora)
if [ "$(kubectl -n "$NS" get deploy jmeter-worker -o jsonpath='{.spec.replicas}' 2>/dev/null)" != 0 ]; then
  echo "There are JMeter workers running (a test in progress?): wait for it to end or"
  echo "kubectl -n $NS scale deploy jmeter-worker --replicas=0"
  exit 1
fi
kubectl -n "$NS" get configmap jmeter-escenarios -o jsonpath='{.data}' | grep -q '"calibracion.properties"' || {
  echo "The 'calibracion' scenario is missing in the cluster: run ./desplegar.sh again"; exit 1; }
valor() { sed -n "s/^$2=//p" "escenarios/$1.properties" | tr -d '\r '; }

kubectl -n "$NS" scale deploy jmeter-worker --replicas=1 >/dev/null
if ! kubectl -n "$NS" rollout status deploy jmeter-worker --timeout=180s >/dev/null; then
  kubectl -n "$NS" get pods -l app=jmeter-worker -o wide
  kubectl -n "$NS" scale deploy jmeter-worker --replicas=0 >/dev/null
  echo "The worker does not start (Pending = it fits in no node: ./desplegar.sh --worker-defecto)."; exit 1
fi
# Consumo de JMeter en reposo (metrics-server de k3s tarda unos segundos en tener datos del pod nuevo)
top_worker() { kubectl -n "$NS" top pod -l app=jmeter-worker --no-headers 2>/dev/null | awk '
  { c = $2; m = $3; c = (c ~ /m$/) ? substr(c, 1, length(c) - 1) / 1000 : c + 0
    m = (m ~ /Gi$/) ? m * 1024 : (m ~ /Ki$/) ? m / 1024 : m + 0; printf "%.3f %d\n", c, m; exit }'; }
BASE=""
for i in $(seq 1 12); do sleep 10; BASE=$(top_worker); [ -n "$BASE" ] && break; done
[ -n "$BASE" ] || { kubectl -n "$NS" scale deploy jmeter-worker --replicas=0 >/dev/null
  echo "kubectl top gives no data for the worker: is metrics-server working? (kubectl -n kube-system get pods)"; exit 1; }

# calibrar <escenario>: lanza la prueba con 1 worker, toma muestras de JMeter (kubectl top) cada 10 s
# y deja en $TMP/<escenario>.jtl el tramo estable: "desde hasta peticiones/s respuesta_media_s %errores"
calibrar() {
  # shellcheck disable=SC2086
  ./lanzar-prueba.sh "$1" externo --workers 1 $OPC_APP > "$TMP/$1.log" 2>&1 &
  PID=$!
  : > "$TMP/$1.muestras"
  while kill -0 "$PID" 2>/dev/null; do
    M=$(top_worker); [ -n "$M" ] && echo "$(date +%s) $M" >> "$TMP/$1.muestras"
    printf "."
    sleep 10
  done
  echo
  wait "$PID" || true     # el veredicto de la calibración no importa (exit 1 = no superada)
  ID=$(sed -n 's|.*cluster-bc/resultados/\([^ ]*\) (informe.*|\1|p' "$TMP/$1.log" | tail -1)
  JTL="resultados/$ID/resultados.jtl"
  if [ -z "$ID" ] || [ ! -s "$JTL" ]; then
    echo "The '$1' test left no results. End of its output:"
    tail -25 "$TMP/$1.log"; exit 1
  fi
  # Tramo estable: desde 20 s después de la rampa (la app ya "caliente") hasta 5 s antes del final.
  # Si la prueba se corta antes de tiempo se mide lo que haya, con un mínimo de 20 s.
  awk -F'\t' -v rampa="$(valor "$1" rampup)" '
    NR == 1 { for (i = 1; i <= NF; i++) col[$i] = i; next }
    { ts[NR] = $col["timeStamp"]; ms[NR] = $col["elapsed"]; ok[NR] = $col["success"]; cod[NR] = $col["responseCode"]
      if (t0 == "" || ts[NR] < t0) t0 = ts[NR]; if (ts[NR] > t1) t1 = ts[NR] }
    END {
      desde = t0 + (rampa + 20) * 1000; hasta = t1 - 5000
      for (i in ts) if (ts[i] >= desde && ts[i] <= hasta) {
        n++; suma += ms[i]; if (ok[i] != "true" && cod[i] !~ /^4[0-9][0-9]$/) err++ }
      seg = (hasta - desde) / 1000
      if (n == 0 || seg < 20) { print "ERROR " (t1 - t0) / 1000; exit }
      printf "%d %d %.3f %.4f %.2f\n", desde / 1000, hasta / 1000, n / seg, suma / n / 1000, 100 * err / n
    }' "$JTL" > "$TMP/$1.jtl"
  if [ "$(cut -d' ' -f1 "$TMP/$1.jtl")" = ERROR ]; then
    read -r _ DURO < "$TMP/$1.jtl"
    echo "The '$1' test only has ${DURO} s of results: too little to measure (check $JTL)."
    exit 1
  fi
}
# Media de CPU y máximo de memoria de JMeter en el tramo estable (si los relojes no cuadran, todas las muestras)
jmeter_en() {  # jmeter_en <escenario> <desde> <hasta>
  R=$(awk -v d="$2" -v h="$3" '$1 >= d && $1 <= h { c += $2; if ($3 > m) m = $3; n++ }
    END { if (n) printf "%.3f %d", c / n, m }' "$TMP/$1.muestras")
  [ -n "$R" ] || R=$(awk '{ c += $2; if ($3 > m) m = $3; n++ } END { if (n) printf "%.3f %d", c / n, m }' "$TMP/$1.muestras")
  echo "$R"
}

# Pausa media entre peticiones de un mismo usuario, leída del plan cargado (no hace falta prueba):
# 2-processing guarda dentro del plan las pausas observadas en los logs (think_time_ms, en ms).
# Es la media de todas ellas; la prueba la escala con factor_pausa del escenario.
kubectl -n "$NS" get configmap jmeter-plan-storm -o jsonpath='{.data.plan\.jmx}' > "$TMP/plan.jmx" 2>/dev/null || true
PAUSA=$(awk '{ i = index($0, "think_time_ms&#34;:"); if (!i) i = index($0, "think_time_ms&quot;:")
               if (!i) i = index($0, "think_time_ms\":")
               if (i) { r = substr($0, i); j = index(r, "path_params"); if (j) r = substr(r, 1, j); print r; exit } }' "$TMP/plan.jmx" |
  grep -o '\[[0-9,]*\]' | tr -d '[]' | tr ',' '\n' | awk 'NF { s += $1; n++ } END { if (n) printf "%.3f %d", s / n / 1000, n }')
if [ -n "$PAUSA" ]; then
  echo "Average pause per user between requests: $(echo "$PAUSA" | awk '{ printf "%.1f s", $1 }')"
  PAUSA=${PAUSA% *}
else
  echo "The loaded plan has no pauses (think_time_ms): calculating as if users made no pauses."
  PAUSA=0
fi

# Prueba pequeña: unos pocos usuarios rápidos (miden lo que gastan la app y JMeter por petición/s)
# y el resto con las pausas reales (miden la memoria de JMeter por usuario)
USUARIOS=$(valor calibracion vusers)
RAPIDOS=$(valor calibracion usuarios_rapidos)
echo "Small test: $RAPIDOS fast users + $(( USUARIOS - ${RAPIDOS:-0} )) users with real pauses, 1 worker, ~2 min"
calibrar calibracion
read -r DESDE HASTA X_CAL R_CAL ERR_CAL < "$TMP/calibracion.jtl"
VENTANA=$(( HASTA - DESDE ))
WK=$(jmeter_en calibracion "$DESDE" "$HASTA")

# La app durante el tramo estable de la prueba (Prometheus, consultado en el momento en que acaba el tramo)
APP_CPU_CAL=$(prom "avg_over_time(sum(rate(container_cpu_usage_seconds_total{$SEL}[30s]))[${VENTANA}s:5s])" "$HASTA")
APP_MEM_CAL=$(prom "max_over_time(sum($(VIVO "container_memory_working_set_bytes{$SEL}" "$SEL"))[${VENTANA}s:5s])" "$HASTA" | awk '{ printf "%d", $1 / 1048576 }')
[ -n "$WK" ] && [ -n "$APP_CPU_CAL" ] || { echo "Missing measurements from the small test (Prometheus or kubectl top)."; exit 1; }

# ============================================================ cálculo y opciones (3.)
awk -v U="$USUARIOS" -v X="$X_CAL" -v R="$R_CAL" -v err="$ERR_CAL" -v margen="$MARGEN" \
    -v pausa="$PAUSA" \
    -v cpu_app="$CPU_APP" -v mem_app="$MEM_APP" \
    -v cpu_rep="$APP_CPU_REPOSO" -v cpu_cal="$APP_CPU_CAL" -v mem_rep="${APP_MEM_REPOSO:-0}" -v mem_cal="${APP_MEM_CAL:-0}" \
    -v base="$BASE" -v wk="$WK" -v ficheronodos="$TMP/nodos" '
function techo(v, paso) { return (v == int(v / paso) * paso) ? v : (int(v / paso) + 1) * paso }
function gb(mi) { return sprintf("%.1f GB", mi / 1024) }
function cpus(c) { s = sprintf("%.2f", c); sub(/0$/, "", s); sub(/\.0$/, "", s); return s }
# Tamaño de cada worker si la inyección se reparte en n: RAM del pod (MiB, múltiplo de 256, mínimo
# 768) y CPU (cores, múltiplo de 0,25). RAM: lo que usa JMeter en reposo + lo de sus usuarios, +30 % de holgura.
function tam(n) {
  ram_w = techo((base_mem + mpu * u_obj / n) * 1.3, 256); if (ram_w < 768) ram_w = 768
  cpu_w = techo(cpu_obj / n + 0.1, 0.25); if (cpu_w < 0.25) cpu_w = 0.25
}
# ¿Caben n workers de (cpu_w, ram_w)? Como Kubernetes (jmeter-workers.yaml los reparte entre nodos):
# cada uno al nodo donde quepa con menos workers y, si empatan, con más RAM libre.
function colocar(n,   i, j, mejor) {
  for (j = 1; j <= nn; j++) { qc[j] = lc[j]; qm[j] = lm[j]; cuenta[j] = 0 }
  for (i = 1; i <= n; i++) {
    mejor = 0
    for (j = 1; j <= nn; j++) if (qc[j] >= cpu_w && qm[j] >= ram_w && (!mejor || cuenta[j] < cuenta[mejor] ||
        (cuenta[j] == cuenta[mejor] && qm[j] > qm[mejor]))) mejor = j
    if (!mejor) return 0
    qc[mejor] -= cpu_w; qm[mejor] -= ram_w; cuenta[mejor]++
  }
  return 1
}
function reparto(   j, s) {
  for (j = 1; j <= nn; j++)
    s = s sprintf("     %-8s %s\n", nombre[j] ":", cuenta[j] ? sprintf("%d worker(s), uses %s and %s CPU → %s and %s CPU left",
        cuenta[j], gb(cuenta[j] * ram_w), cpus(cuenta[j] * cpu_w), gb(qm[j]), cpus(qc[j])) : sprintf("not used (%s and %s CPU free)", gb(lm[j]), cpus(lc[j])))
  return s
}
function comando(n) {
  return sprintf("     → ./desplegar.sh --worker-ram %dMi --worker-cpu %s\n       ./lanzar-prueba.sh <escenario> externo --workers %d\n", ram_w, cpus(cpu_w), n)
}
BEGIN {
  split(base, b, " "); base_cpu = b[1]; base_mem = b[2]
  split(wk, w, " "); wk_cpu = w[1]; wk_mem = w[2]
  while ((getline linea < ficheronodos) > 0) { split(linea, c, " "); nn++; nombre[nn] = c[1]; lc[nn] = c[3]; lm[nn] = c[5]; tot_c += c[3]; tot_m += c[5] }

  z = pausa + 0                                            # pausa de cada usuario entre peticiones (s), del plan

  # --- La app: cuánto gasta por petición/s y hasta dónde llega
  cpu_pp = (cpu_cal - cpu_rep) / X
  if (cpu_cal - cpu_rep < 0.02) {
    printf "  The app barely uses CPU in the small test (%.3f cores): raise usuarios_rapidos in escenarios/calibracion.properties and run again.\n", cpu_cal - cpu_rep
    exit 1
  }
  x_cpu = (cpu_app - cpu_rep) / cpu_pp; x_max = x_cpu; cuello = "CPU"
  mem_pp = (mem_cal - mem_rep) / X
  if (mem_pp > 0.5) { x_mem = (mem_app * 0.9 - mem_rep) / mem_pp; if (x_mem < x_max) { x_max = x_mem; cuello = "memory" } }
  print "Small test: the app uses"
  printf "   %.4f CPU per request/s → with %s CPU it handles ~%d requests/s\n", cpu_pp, cpus(cpu_app), x_cpu
  if (mem_pp > 0.5) printf "   %.1f MiB per request/s → with %s it handles ~%d\n", mem_pp, gb(mem_app), x_mem
  printf "  Estimated capacity: ~%d requests/s (%s runs out first)\n", x_max, cuello

  # --- Usuarios (con las pausas reales, como en las pruebas de verdad) e inyección (+margen)
  u_obj = x_max * (z + R) * (1 + margen / 100)             # ley de Little: usuarios = peticiones/s × tiempo por vuelta
  x_obj = x_max * (1 + margen / 100)
  cpu_obj = wk_cpu / X * x_obj                             # CPU de JMeter por petición/s (incluye su reposo)
  # MiB de JMeter por usuario: lo que crece su memoria con todos los usuarios de la prueba pequeña
  # (casi todos con pausas reales, como en una prueba de verdad), con un mínimo de 0,5
  mpu = (wk_mem - base_mem) / U; if (mpu < 0.5) mpu = 0.5
  printf "  Users needed: ~%d\n", u_obj
  printf "  JMeter uses ~%.4f CPU per request/s and ~%.1f MiB per user\n", wk_cpu / X, mpu
  tam(1)
  printf "\nInjection needed: ~%s and ~%s CPU (in 1 worker)\n\n", gb(ram_w), cpus(cpu_w)

  # ============================================================ 3. OPCIONES
  print "=== OPTIONS ==="
  for (n = 1; n <= 8; n++) { tam(n); if (colocar(n)) { primero = n; break } }
  if (primero) {
    printf "✓ Enough: you have %s and %s CPU free on the injection nodes.\n", gb(tot_m), cpus(tot_c)
    print "  Options:"
    letra = 0
    for (n = primero; n <= 8 && letra < 3; n++) {
      tam(n); if (!colocar(n)) continue
      if (n > primero && n > nn) break                       # más workers que nodos ya no aporta nada
      printf "\n  %c) %d worker(s) with %s and %s CPU\n", 97 + letra++, n, gb(ram_w), cpus(cpu_w)
      printf "%s%s", reparto(), comando(n)
    }
    exit 0
  }

  # --- No cabe: cuánto falta y opciones
  k = nn; tam(k)                                             # un worker por nodo
  printf "✗ Not enough: you would need %d worker(s) with %s and %s CPU (one per node),\n", k, gb(ram_w), cpus(cpu_w)
  printf "  and you have %s and %s CPU free in total.\n\n", gb(tot_m), cpus(tot_c)
  print "  a) Give the injection nodes more resources"
  for (j = 1; j <= nn; j++) {
    fm = ram_w - lm[j]; fc = cpu_w - lc[j]
    if (fm > 0 && fc > 0) printf "     %-8s +%s RAM and +%s CPU\n", nombre[j] ":", gb(techo(fm, 512)), cpus(techo(fc, 1))
    else if (fm > 0)      printf "     %-8s +%s RAM\n", nombre[j] ":", gb(techo(fm, 512))
    else if (fc > 0)      printf "     %-8s +%s CPU\n", nombre[j] ":", cpus(techo(fc, 1))
    else printf "     %-8s already fits\n", nombre[j] ":"
  }
  k1 = nn + 1; tam(k1)
  print "\n  b) Add an injection node (rol=worker) with at least"
  printf "     %s and %s CPU free; then %d workers with %s and %s CPU (if they fit on the current nodes).\n", gb(ram_w), cpus(cpu_w), k1, gb(ram_w), cpus(cpu_w)
  print "\n  c) Test anyway without saturating the app. One worker per node, with the size you choose:"
  printf "     → ./desplegar.sh --worker-ram <RAM> --worker-cpu <CPU>\n       ./lanzar-prueba.sh <escenario> externo --workers %d\n", nn
  print "     The test will measure how the app behaves up to that point, but not its limit."
}' | tee "resultados/$ID/dimensionado.txt"
echo
echo "(Saved in cluster-bc/resultados/$ID/dimensionado.txt)"
