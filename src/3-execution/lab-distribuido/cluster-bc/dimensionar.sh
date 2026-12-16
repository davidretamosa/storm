#!/bin/sh
# Computes how much injection is needed to saturate the app and SUGGESTS how to split it into workers.
# It changes nothing: the resources are chosen afterwards with ./desplegar.sh --worker-ram/--worker-cpu and
# the number of workers with ./lanzar-prueba.sh --workers N.
#
# Usage, on pcb from lab-distribuido/cluster-bc (with the plan already loaded: ./cargar-plan.sh):
#   ./dimensionar.sh [--prometheus URL] [--contenedor NAME] [--namespace-app NS] [--selector S]
#                    [--margen PERCENT] [--host IP] [--puerto N]
#   --prometheus     Prometheus that measures the app      (default http://192.168.10.1:30090, PC A)
#   --contenedor     (container) app name in Kubernetes    (default objetivo): it looks for the
#                    container with that name and, if Prometheus does not tell it apart (Docker Desktop
#                    only gives per-pod metrics), the pods whose name starts with it
#   --namespace-app  the app's namespace                   (default lab-jmeter)
#   --selector       the app's Prometheus labels, verbatim, if the above does not work
#                    (example: --selector 'namespace="banca",pod=~"api-.*",container=""')
#   --margen         (margin) margin over the computed value, in %  (default 30)
#   --host/--puerto  where the app is, as in lanzar-prueba.sh
#
# What it does:
#   1. Injection nodes: what is free on each node with rol=worker (./nodos.sh).
#   2. The app: its resources (container limits or, if it has none, the machine's) according to
#      Prometheus (cAdvisor metrics); it only counts the live replicas. The mean pause of each
#      user between requests is read from the loaded plan (think_time_ms, the pauses 2-processing
#      took from the logs). Then, a small test (escenarios/calibracion, 1 worker, ~2 min):
#      5 users with very short pauses, to measure how much the app and JMeter use per request/s, and
#      300 with the real pauses, to measure how much memory JMeter uses per user.
#      With that: estimated capacity of the app, users (with the real pauses, as in real
#      tests) to reach it and the injection needed.
#   The output is in English.
#   3. Options: if it fits, several ways to split it (1 big worker, several small ones...) with what
#      it would take up and leave free on each node; if it does not fit, how much is missing and what to do
#      (enlarge the VMs, add a node or test anyway as far as it goes).
# It is an ESTIMATE: with little load each request usually costs less than near the limit, hence
# the margin. The result is also saved in resultados/<calibration test>/dimensionado.txt.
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

# --- Prometheus: value of a query that returns a single number (empty if there is no data)
prom() {  # prom <query> [moment in epoch seconds]
  if [ -n "$2" ]; then
    curl -s -m 10 -G "$PROM/api/v1/query" --data-urlencode "query=$1" --data-urlencode "time=$2"
  else
    curl -s -m 10 -G "$PROM/api/v1/query" --data-urlencode "query=$1"
  fi | sed -n 's/.*"value":\[[^,]*,"\([^"]*\)"\].*/\1/p' | grep -v -i nan | head -1
}

# ============================================================ 1. INJECTION NODES
./nodos.sh
./nodos.sh --datos > "$TMP/nodos"
echo

# ============================================================ 2. WHAT IS NEEDED TO SATURATE THE APP
echo "=== WHAT IT TAKES TO SATURATE THE APP ==="
if ! curl -s -m 5 -o /dev/null "$PROM/-/ready"; then
  echo "Cannot reach Prometheus at $PROM (is PC A on? firewall?). Change the URL with --prometheus."
  exit 1
fi
# LIVE replicas: for a while Prometheus keeps returning the series of pods that no longer exist (for
# example, the old ones after redeploying the app), so only the pods that have used some
# CPU in the last minute count (a running app always uses something). VIVO() filters any
# query to those pods.
VIVO() { echo "($1 and on(pod) (rate(container_cpu_usage_seconds_total{$2}[1m]) > 0))"; }
vivos() { prom "count($(VIVO "container_memory_working_set_bytes{$1}" "$1"))"; }
# The app's labels in Prometheus (cAdvisor). First the container by its name; if there is none
# (Docker Desktop does not tell containers apart, only pods: container=""), the pods whose name starts with it.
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
# The app's resources: container limit (per replica) or, if it has none, the machine's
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

# The app's idle usage, before the test
APP_CPU_REPOSO=$(prom "sum(rate(container_cpu_usage_seconds_total{$SEL}[1m]))"); APP_CPU_REPOSO=${APP_CPU_REPOSO:-0}
APP_MEM_REPOSO=$(prom "sum($(VIVO "container_memory_working_set_bytes{$SEL}" "$SEL"))" | awk '{ printf "%d", $1 / 1048576 }')

# --- Calibration test: 1 worker (with whatever resources it has now)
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
# JMeter's idle usage (k3s metrics-server takes a few seconds to have data for the new pod)
top_worker() { kubectl -n "$NS" top pod -l app=jmeter-worker --no-headers 2>/dev/null | awk '
  { c = $2; m = $3; c = (c ~ /m$/) ? substr(c, 1, length(c) - 1) / 1000 : c + 0
    m = (m ~ /Gi$/) ? m * 1024 : (m ~ /Ki$/) ? m / 1024 : m + 0; printf "%.3f %d\n", c, m; exit }'; }
BASE=""
for i in $(seq 1 12); do sleep 10; BASE=$(top_worker); [ -n "$BASE" ] && break; done
[ -n "$BASE" ] || { kubectl -n "$NS" scale deploy jmeter-worker --replicas=0 >/dev/null
  echo "kubectl top gives no data for the worker: is metrics-server working? (kubectl -n kube-system get pods)"; exit 1; }

# calibrar <scenario>: launches the test with 1 worker, samples JMeter (kubectl top) every 10 s
# and leaves in $TMP/<scenario>.jtl the stable window: "from to requests/s mean_response_s %errors"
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
  wait "$PID" || true     # the calibration verdict does not matter (exit 1 = failed)
  ID=$(sed -n 's|.*cluster-bc/resultados/\([^ ]*\) (informe.*|\1|p' "$TMP/$1.log" | tail -1)
  JTL="resultados/$ID/resultados.jtl"
  if [ -z "$ID" ] || [ ! -s "$JTL" ]; then
    echo "The '$1' test left no results. End of its output:"
    tail -25 "$TMP/$1.log"; exit 1
  fi
  # Stable window: from 20 s after the ramp-up (the app already "warm") until 5 s before the end.
  # If the test is cut short, whatever there is gets measured, with a minimum of 20 s.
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
# Mean CPU and maximum memory of JMeter in the stable window (if the clocks do not match, all the samples)
jmeter_en() {  # jmeter_en <scenario> <from> <to>
  R=$(awk -v d="$2" -v h="$3" '$1 >= d && $1 <= h { c += $2; if ($3 > m) m = $3; n++ }
    END { if (n) printf "%.3f %d", c / n, m }' "$TMP/$1.muestras")
  [ -n "$R" ] || R=$(awk '{ c += $2; if ($3 > m) m = $3; n++ } END { if (n) printf "%.3f %d", c / n, m }' "$TMP/$1.muestras")
  echo "$R"
}

# Mean pause between requests of the same user, read from the loaded plan (no test needed):
# 2-processing stores the pauses observed in the logs inside the plan (think_time_ms, in ms).
# It is the mean of all of them; the test scales it with the scenario's factor_pausa.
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

# Small test: a few fast users (they measure what the app and JMeter use per request/s)
# and the rest with the real pauses (they measure JMeter's memory per user)
USUARIOS=$(valor calibracion vusers)
RAPIDOS=$(valor calibracion usuarios_rapidos)
echo "Small test: $RAPIDOS fast users + $(( USUARIOS - ${RAPIDOS:-0} )) users with real pauses, 1 worker, ~2 min"
calibrar calibracion
read -r DESDE HASTA X_CAL R_CAL ERR_CAL < "$TMP/calibracion.jtl"
VENTANA=$(( HASTA - DESDE ))
WK=$(jmeter_en calibracion "$DESDE" "$HASTA")

# The app during the test's stable window (Prometheus, queried at the moment the window ends)
APP_CPU_CAL=$(prom "avg_over_time(sum(rate(container_cpu_usage_seconds_total{$SEL}[30s]))[${VENTANA}s:5s])" "$HASTA")
APP_MEM_CAL=$(prom "max_over_time(sum($(VIVO "container_memory_working_set_bytes{$SEL}" "$SEL"))[${VENTANA}s:5s])" "$HASTA" | awk '{ printf "%d", $1 / 1048576 }')
[ -n "$WK" ] && [ -n "$APP_CPU_CAL" ] || { echo "Missing measurements from the small test (Prometheus or kubectl top)."; exit 1; }

# ============================================================ computation and options (3.)
awk -v U="$USUARIOS" -v X="$X_CAL" -v R="$R_CAL" -v err="$ERR_CAL" -v margen="$MARGEN" \
    -v pausa="$PAUSA" \
    -v cpu_app="$CPU_APP" -v mem_app="$MEM_APP" \
    -v cpu_rep="$APP_CPU_REPOSO" -v cpu_cal="$APP_CPU_CAL" -v mem_rep="${APP_MEM_REPOSO:-0}" -v mem_cal="${APP_MEM_CAL:-0}" \
    -v base="$BASE" -v wk="$WK" -v ficheronodos="$TMP/nodos" '
function techo(v, paso) { return (v == int(v / paso) * paso) ? v : (int(v / paso) + 1) * paso }
function gb(mi) { return sprintf("%.1f GB", mi / 1024) }
function cpus(c) { s = sprintf("%.2f", c); sub(/0$/, "", s); sub(/\.0$/, "", s); return s }
# Size of each worker if the injection is split into n: pod RAM (MiB, multiple of 256, minimum
# 768) and CPU (cores, multiple of 0.25). RAM: what JMeter uses idle + what its users use, +30 % headroom.
function tam(n) {
  ram_w = techo((base_mem + mpu * u_obj / n) * 1.3, 256); if (ram_w < 768) ram_w = 768
  cpu_w = techo(cpu_obj / n + 0.1, 0.25); if (cpu_w < 0.25) cpu_w = 0.25
}
# Do n workers of (cpu_w, ram_w) fit? Like Kubernetes (jmeter-workers.yaml spreads them across nodes):
# each one to the node where it fits with the fewest workers and, on a tie, with the most free RAM.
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

  z = pausa + 0                                            # pause of each user between requests (s), from the plan

  # --- The app: how much it uses per request/s and how far it goes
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

  # --- Users (with the real pauses, as in real tests) and injection (+margin)
  u_obj = x_max * (z + R) * (1 + margen / 100)             # Little law: users = requests/s × time per loop
  x_obj = x_max * (1 + margen / 100)
  cpu_obj = wk_cpu / X * x_obj                             # JMeter CPU per request/s (includes its idle usage)
  # JMeter MiB per user: how much its memory grows with all the users of the small test
  # (almost all with real pauses, as in a real test), with a minimum of 0.5
  mpu = (wk_mem - base_mem) / U; if (mpu < 0.5) mpu = 0.5
  printf "  Users needed: ~%d\n", u_obj
  printf "  JMeter uses ~%.4f CPU per request/s and ~%.1f MiB per user\n", wk_cpu / X, mpu
  tam(1)
  printf "\nInjection needed: ~%s and ~%s CPU (in 1 worker)\n\n", gb(ram_w), cpus(cpu_w)

  # ============================================================ 3. OPTIONS
  print "=== OPTIONS ==="
  for (n = 1; n <= 8; n++) { tam(n); if (colocar(n)) { primero = n; break } }
  if (primero) {
    printf "✓ Enough: you have %s and %s CPU free on the injection nodes.\n", gb(tot_m), cpus(tot_c)
    print "  Options:"
    letra = 0
    for (n = primero; n <= 8 && letra < 3; n++) {
      tam(n); if (!colocar(n)) continue
      if (n > primero && n > nn) break                       # more workers than nodes no longer helps
      printf "\n  %c) %d worker(s) with %s and %s CPU\n", 97 + letra++, n, gb(ram_w), cpus(cpu_w)
      printf "%s%s", reparto(), comando(n)
    }
    exit 0
  }

  # --- It does not fit: how much is missing and options
  k = nn; tam(k)                                             # one worker per node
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
