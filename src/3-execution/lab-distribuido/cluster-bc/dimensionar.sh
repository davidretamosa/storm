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
#   --sin-pausas     calcula para una prueba sin pausas (factor_pausa=0 en el escenario): cada usuario
#                    pide sin parar, así que hacen falta muchos menos usuarios (y menos memoria)
#   --host/--puerto  dónde está la app, como en lanzar-prueba.sh
#
# Qué hace:
#   1. Nodos de inyección: lo libre en cada nodo con rol=worker (./nodos.sh).
#   2. La app: sus recursos (límites del contenedor o, si no tiene, los de la máquina) según
#      Prometheus (métricas de cAdvisor). La pausa media de cada usuario entre peticiones se lee
#      del plan cargado (think_time_ms, las pausas que 2-processing sacó de los logs). Después, una
#      prueba pequeña casi sin pausas (escenarios/calibracion, 1 worker, ~2 min): pocos usuarios con
#      pausas muy cortas, para medir cuánto gastan la app y JMeter por petición/s.
#      Con eso: capacidad estimada de la app, usuarios para llegar a ella e inyección necesaria.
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
SIN_PAUSAS=0
while [ $# -gt 0 ]; do
  case "$1" in
    --prometheus)    PROM="${2:?}"; shift 2 ;;
    --contenedor)    CONTENEDOR="${2:?}"; shift 2 ;;
    --namespace-app) NS_APP="${2:?}"; shift 2 ;;
    --selector)      SEL="${2:?}"; shift 2 ;;
    --sin-pausas)    SIN_PAUSAS=1; shift ;;
    --margen)        MARGEN="${2:?}"; shift 2 ;;
    --host|--puerto) OPC_APP="$OPC_APP $1 ${2:?}"; shift 2 ;;
    *) echo "Opción desconocida: $1 (ver la cabecera de dimensionar.sh)"; exit 1 ;;
  esac
done
MARGEN="${MARGEN%\%}"
case "$MARGEN" in ''|*[!0-9]*) echo "--margen necesita un número (por ejemplo 30)"; exit 1 ;; esac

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
echo "=== QUÉ HACE FALTA PARA SATURAR LA APP ==="
if ! curl -s -m 5 -o /dev/null "$PROM/-/ready"; then
  echo "No se llega a Prometheus en $PROM (¿PC A encendido? ¿firewall?). Cambia la URL con --prometheus."
  exit 1
fi
# Etiquetas de la app en Prometheus (cAdvisor). Primero el contenedor por su nombre; si no hay
# (Docker Desktop no distingue contenedores, solo pods: container=""), los pods que empiezan por ese nombre.
if [ -n "$SEL" ]; then
  PODS_APP=$(prom "count(container_memory_working_set_bytes{$SEL})")
else
  for S in "namespace=\"$NS_APP\",container=\"$CONTENEDOR\"" \
           "namespace=\"$NS_APP\",pod=~\"$CONTENEDOR-.*\",container=\"\""; do
    PODS_APP=$(prom "count(container_memory_working_set_bytes{$S})")
    [ -n "$PODS_APP" ] && { SEL="$S"; break; }
  done
fi
if [ -z "$PODS_APP" ]; then
  echo "Prometheus ($PROM) no tiene métricas de la app '$CONTENEDOR' en el namespace '$NS_APP'."
  echo "Pods que sí ve en ese namespace:"
  curl -s -m 10 -G "$PROM/api/v1/query" --data-urlencode "query=count by (pod, container) (container_memory_working_set_bytes{namespace=\"$NS_APP\"})" |
    grep -o '"pod":"[^"]*"\|"container":"[^"]*"' | paste - - | sed 's/^/  /' | sort -u
  echo "Indica la app con --contenedor <nombre> / --namespace-app <ns>, o con --selector."
  exit 1
fi
echo "App en Prometheus: {$SEL}"
# Recursos de la app: límite del contenedor (por réplica) o, si no tiene, los de la máquina
CUOTA=$(prom "max(container_spec_cpu_quota{$SEL})")
PERIODO=$(prom "max(container_spec_cpu_period{$SEL})")
if [ -n "$CUOTA" ] && [ -n "$PERIODO" ] && awk -v q="$CUOTA" 'BEGIN { exit !(q > 0) }'; then
  CPU_APP=$(awk -v q="$CUOTA" -v p="$PERIODO" -v n="$PODS_APP" 'BEGIN { printf "%.2f", q / p * n }')
  ORIGEN_CPU="límite del contenedor"
else
  CPU_APP=$(prom "max(machine_cpu_cores)")
  ORIGEN_CPU="sin límite: los cores de su máquina"
fi
MEM_LIM=$(prom "max(container_spec_memory_limit_bytes{$SEL})")
if [ -n "$MEM_LIM" ] && awk -v m="$MEM_LIM" 'BEGIN { exit !(m > 0) }'; then
  MEM_APP=$(awk -v m="$MEM_LIM" -v n="$PODS_APP" 'BEGIN { printf "%d", m * n / 1048576 }')
  ORIGEN_MEM="límite del contenedor"
else
  MEM_APP=$(prom "max(machine_memory_bytes)" | awk '{ printf "%d", $1 / 1048576 }')
  ORIGEN_MEM="sin límite: la memoria de su máquina"
fi
[ -n "$CPU_APP" ] && [ -n "$MEM_APP" ] || { echo "Prometheus no da los recursos de la app (machine_cpu_cores / machine_memory_bytes)."; exit 1; }
printf "App (%s, %s réplica(s)): %s CPU (%s), %.1f GB (%s)\n" "$CONTENEDOR" "$PODS_APP" "$CPU_APP" "$ORIGEN_CPU" \
  "$(awk -v m="$MEM_APP" 'BEGIN { print m / 1024 }')" "$ORIGEN_MEM"

# Consumo de la app en reposo, antes de la prueba
APP_CPU_REPOSO=$(prom "sum(rate(container_cpu_usage_seconds_total{$SEL}[1m]))"); APP_CPU_REPOSO=${APP_CPU_REPOSO:-0}
APP_MEM_REPOSO=$(prom "sum(container_memory_working_set_bytes{$SEL})" | awk '{ printf "%d", $1 / 1048576 }')

# --- Prueba de calibración: 1 worker (con los recursos que tenga ahora), sin pausas
if [ "$(kubectl -n "$NS" get deploy jmeter-worker -o jsonpath='{.spec.replicas}' 2>/dev/null)" != 0 ]; then
  echo "Hay workers de JMeter arrancados (¿una prueba en marcha?): espera a que acabe o"
  echo "kubectl -n $NS scale deploy jmeter-worker --replicas=0"
  exit 1
fi
kubectl -n "$NS" get configmap jmeter-escenarios -o jsonpath='{.data}' | grep -q '"calibracion.properties"' || {
  echo "Falta el escenario 'calibracion' en el clúster: vuelve a ejecutar ./desplegar.sh"; exit 1; }
valor() { sed -n "s/^$2=//p" "escenarios/$1.properties" | tr -d '\r '; }

kubectl -n "$NS" scale deploy jmeter-worker --replicas=1 >/dev/null
if ! kubectl -n "$NS" rollout status deploy jmeter-worker --timeout=180s >/dev/null; then
  kubectl -n "$NS" get pods -l app=jmeter-worker -o wide
  kubectl -n "$NS" scale deploy jmeter-worker --replicas=0 >/dev/null
  echo "El worker no arranca (Pending = no cabe en ningún nodo: ./desplegar.sh --worker-defecto)."; exit 1
fi
# Consumo de JMeter en reposo (metrics-server de k3s tarda unos segundos en tener datos del pod nuevo)
top_worker() { kubectl -n "$NS" top pod -l app=jmeter-worker --no-headers 2>/dev/null | awk '
  { c = $2; m = $3; c = (c ~ /m$/) ? substr(c, 1, length(c) - 1) / 1000 : c + 0
    m = (m ~ /Gi$/) ? m * 1024 : (m ~ /Ki$/) ? m / 1024 : m + 0; printf "%.3f %d\n", c, m; exit }'; }
BASE=""
for i in $(seq 1 12); do sleep 10; BASE=$(top_worker); [ -n "$BASE" ] && break; done
[ -n "$BASE" ] || { kubectl -n "$NS" scale deploy jmeter-worker --replicas=0 >/dev/null
  echo "kubectl top no da datos del worker: ¿funciona metrics-server? (kubectl -n kube-system get pods)"; exit 1; }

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
    echo "La prueba '$1' no ha dejado resultados. Final de su salida:"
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
    echo "La prueba '$1' solo tiene resultados de ${DURO} s: demasiado poco para medir (revisa $JTL)."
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
  echo "Pausa media de cada usuario entre peticiones (del plan): $(echo "$PAUSA" | awk '{ printf "%.1f s (%d pausas observadas en los logs)", $1, $2 }')"
  PAUSA=${PAUSA% *}
else
  echo "El plan cargado no trae pausas (think_time_ms): se calcula como si los usuarios no hicieran pausas."
  PAUSA=0
fi

# Prueba pequeña sin pausas: carga suficiente para medir cuánto gastan la app y JMeter por petición/s
USUARIOS=$(valor calibracion vusers)
echo "Prueba pequeña: $USUARIOS usuarios casi sin pausas, 1 worker, ~2 min (escenarios/calibracion.properties)"
calibrar calibracion
read -r DESDE HASTA X_CAL R_CAL ERR_CAL < "$TMP/calibracion.jtl"
VENTANA=$(( HASTA - DESDE ))
WK=$(jmeter_en calibracion "$DESDE" "$HASTA")

# La app durante el tramo estable de la prueba (Prometheus, consultado en el momento en que acaba el tramo)
APP_CPU_CAL=$(prom "avg_over_time(sum(rate(container_cpu_usage_seconds_total{$SEL}[30s]))[${VENTANA}s:5s])" "$HASTA")
APP_MEM_CAL=$(prom "max_over_time(sum(container_memory_working_set_bytes{$SEL})[${VENTANA}s:5s])" "$HASTA" | awk '{ printf "%d", $1 / 1048576 }')
[ -n "$WK" ] && [ -n "$APP_CPU_CAL" ] || { echo "Faltan medidas de la calibración (Prometheus o kubectl top)."; exit 1; }

# ============================================================ cálculo y opciones (3.)
awk -v U="$USUARIOS" -v X="$X_CAL" -v R="$R_CAL" -v err="$ERR_CAL" -v margen="$MARGEN" \
    -v pausa="$PAUSA" -v sin_pausas="$SIN_PAUSAS" \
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
    s = s sprintf("     %-8s %s\n", nombre[j] ":", cuenta[j] ? sprintf("%d worker(s), ocupa %s y %s CPU → le quedan %s y %s CPU",
        cuenta[j], gb(cuenta[j] * ram_w), cpus(cuenta[j] * cpu_w), gb(qm[j]), cpus(qc[j])) : sprintf("no se usa (%s y %s CPU libres)", gb(lm[j]), cpus(lc[j])))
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
  printf "Prueba pequeña (%d usuarios casi sin pausas): %.1f peticiones/s, respuesta media %d ms, %.2f %% errores del servidor\n", U, X, R * 1000, err
  if (err > 1) print "  Aviso: la app ya da errores con esta carga; la estimación puede no ser fiable (baja vusers en escenarios/calibracion.properties)."

  # --- La app: cuánto gasta por petición/s y hasta dónde llega
  cpu_pp = (cpu_cal - cpu_rep) / X
  if (cpu_cal - cpu_rep < 0.02) {
    printf "  La app apenas gasta CPU en la prueba (%.3f cores): sube vusers en escenarios/calibracion.properties y repite.\n", cpu_cal - cpu_rep
    exit 1
  }
  x_cpu = (cpu_app - cpu_rep) / cpu_pp; x_max = x_cpu; cuello = "CPU"
  mem_pp = (mem_cal - mem_rep) / X
  if (mem_pp > 0.5) { x_mem = (mem_app * 0.9 - mem_rep) / mem_pp; if (x_mem < x_max) { x_max = x_mem; cuello = "memoria" } }
  printf "  La app gasta %.4f CPU por petición/s → con %s CPU aguanta ~%d peticiones/s", cpu_pp, cpus(cpu_app), x_cpu
  if (mem_pp > 0.5) printf "\n  y gasta %.1f MiB por petición/s → con %s aguanta ~%d (en Java es menos fiable: la memoria no crece lineal)", mem_pp, gb(mem_app), x_mem
  printf "\n  Capacidad estimada: ~%d peticiones/s (se acaba antes la %s)\n", x_max, cuello

  # --- Usuarios e inyección para llegar ahí (+margen)
  printf "  Usuarios para llegar: ~%d con las pausas reales (una petición cada %.1f s) o ~%d sin pausas\n", \
    x_max * (z + R) * (1 + margen / 100), z + R, x_max * R * (1 + margen / 100) + 1
  if (sin_pausas) { z = 0; print "  (Se calcula SIN pausas, --sin-pausas: la prueba debe usar factor_pausa=0.)" }
  else print "  (Se calcula CON las pausas reales; para una prueba sin pausas, factor_pausa=0: ./dimensionar.sh --sin-pausas)"
  u_obj = x_max * (z + R) * (1 + margen / 100)             # ley de Little: usuarios = peticiones/s × tiempo por vuelta
  x_obj = x_max * (1 + margen / 100)
  cpu_obj = wk_cpu / X * x_obj                             # CPU de JMeter por petición/s (incluye su reposo)
  # MiB de JMeter por usuario: con pocos usuarios la medida mezcla el gasto por petición, así que se
  # acota a lo típico de JMeter (entre 1 y 3 MiB por usuario)
  mpu = (wk_mem - base_mem) / U; if (mpu < 1) mpu = 1; if (mpu > 3) mpu = 3
  tam(1)
  printf "  JMeter gasta ~%.4f CPU por petición/s y ~%.1f MiB por usuario (aprox.)\n", wk_cpu / X, mpu
  printf "Inyección necesaria: ~%s y ~%s CPU (en 1 worker)\n\n", gb(ram_w), cpus(cpu_w)

  # ============================================================ 3. OPCIONES
  print "=== OPCIONES ==="
  for (n = 1; n <= 8; n++) { tam(n); if (colocar(n)) { primero = n; break } }
  if (primero) {
    printf "✓ Hay suficiente: tienes %s y %s CPU libres en los nodos de inyección.\n", gb(tot_m), cpus(tot_c)
    print "  Opciones (solo lo necesario; puedes dar más a los workers, pero no hace falta para saturar la app):"
    letra = 0
    for (n = primero; n <= 8 && letra < 3; n++) {
      tam(n); if (!colocar(n)) continue
      if (n > primero && n > nn) break                       # más workers que nodos ya no aporta nada
      printf "\n  %c) %d worker(s) de %s y %s CPU\n", 97 + letra++, n, gb(ram_w), cpus(cpu_w)
      printf "%s%s", reparto(), comando(n)
    }
    print "\nLo eliges tú: puedes ajustar --worker-ram / --worker-cpu a lo que quieras dedicar de cada nodo."
    exit 0
  }

  # --- No cabe: cuánto falta y opciones
  k = nn; tam(k)                                             # un worker por nodo
  printf "✗ No hay suficiente: harían falta %d worker(s) de %s y %s CPU (uno por nodo),\n", k, gb(ram_w), cpus(cpu_w)
  printf "  y tienes %s y %s CPU libres en total.\n\n", gb(tot_m), cpus(tot_c)
  print "  a) Ampliar las VMs (apagarlas, subir su RAM/CPU en Hyper-V y volverlas a encender):"
  for (j = 1; j <= nn; j++) {
    fm = ram_w - lm[j]; fc = cpu_w - lc[j]
    if (fm > 0 && fc > 0) printf "     %-8s +%s de RAM y +%s CPU\n", nombre[j] ":", gb(techo(fm, 512)), cpus(techo(fc, 1))
    else if (fm > 0)      printf "     %-8s +%s de RAM\n", nombre[j] ":", gb(techo(fm, 512))
    else if (fc > 0)      printf "     %-8s +%s CPU\n", nombre[j] ":", cpus(techo(fc, 1))
    else printf "     %-8s ya le cabe\n", nombre[j] ":"
  }
  print "     Comprueba que el PC que tiene las VMs tiene esa RAM libre (PowerShell en ese PC):"
  print "       [math]::Round((Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory/1MB,1)"
  print "     y luego, con la VM apagada: Set-VMMemory <vm> -StartupBytes <N>GB ; Set-VMProcessor <vm> -Count <N>"
  k1 = nn + 1; tam(k1)
  printf "\n  b) Añadir un nodo de inyección (otra VM u otro PC con k3s-agent y rol=worker) con al menos\n"
  printf "     %s y %s CPU libres; después %d workers de %s y %s CPU (si a los nodos actuales les caben).\n", gb(ram_w), cpus(cpu_w), k1, gb(ram_w), cpus(cpu_w)
  print "\n  c) Probar igualmente sin llegar a saturar la app. Un worker por nodo, del tamaño que elijas:"
  printf "     %-42s %s\n", "Recursos para cada worker", "Se llegaría aprox. a"
  mc = lc[1]; mm = lm[1]; for (j = 2; j <= nn; j++) { if (lc[j] < mc) mc = lc[j]; if (lm[j] < mm) mm = lm[j] }
  split("100 75 50", pct, " ")
  for (i = 1; i <= 3; i++) {
    ram_w = int(mm * pct[i] / 100 / 256) * 256; cpu_w = int(mc * pct[i] / 100 / 0.25) * 0.25
    if (ram_w < 768 || cpu_w < 0.25) continue
    usu = nn * (ram_w / 1.3 - base_mem) / mpu                 # usuarios que caben en los workers
    xi = usu / (z + R); xc = nn * cpu_w / (wk_cpu / X); if (xc < xi) xi = xc
    llega = 100 * xi / x_max; if (llega > 100) llega = 100
    printf "     %-42s %s de la capacidad de la app\n", sprintf("%s y %s CPU (%d %% de lo libre)", gb(ram_w), cpus(cpu_w), pct[i]), \
      (llega < 1) ? "<1 %" : sprintf("~%d %%", llega)
  }
  printf "     → ./desplegar.sh --worker-ram <RAM> --worker-cpu <CPU>\n       ./lanzar-prueba.sh <escenario> externo --workers %d\n", nn
  print "     La prueba medirá cómo se comporta la app hasta ese punto, pero no su límite."
}' | tee "resultados/$ID/dimensionado.txt"
echo
echo "(Guardado en cluster-bc/resultados/$ID/dimensionado.txt)"
