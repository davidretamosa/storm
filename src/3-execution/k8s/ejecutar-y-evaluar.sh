
#!/bin/sh

# STORM - JMeter execution and evaluation

JTL="$RESULTADOS/resultados.jtl"
VEREDICTO="$RESULTADOS/veredicto.txt"

mkdir -p "$RESULTADOS"

PLAN=/test/plan.jmx
COPIA=/tmp/plan.jmx

cp "$PLAN" "$COPIA"

# Add Backend Listener if missing.
if ! grep -q "<BackendListener" "$PLAN"; then
  echo "Adding Backend Listener."

  awk -v bloque=/scripts/backend-listener.xml '
    { print }
    tras_testplan && /<hashTree>/ {
      while ((getline linea < bloque) > 0) {
        if (dentro || linea ~ /<BackendListener/) {
          dentro = 1
          print linea
        }
      }
      tras_testplan = 0
    }
    /<\/TestPlan>/ { tras_testplan = 1 }
  ' "$PLAN" > "$COPIA"
fi

# Scale observed think times when present.
if grep -q 'Long.parseLong(vars.get("stormThinkMs") ?: "0")' "$COPIA"; then
  sed -i \
    's|Long.parseLong(vars.get("stormThinkMs") ?: "0")|Math.round(Long.parseLong(vars.get("stormThinkMs") ?: "0") * Double.parseDouble(props.getProperty("factor_pausa", "1")))|' \
    "$COPIA"
fi

NUM_WORKERS=0

[ -n "$WORKERS" ] && NUM_WORKERS=$(
  echo "$WORKERS" | tr ',' '\n' | grep -c .
)

# Replace the original plan with its writable copy.
ANTERIOR=""

for arg in "$@"; do
  shift

  [ "$arg" = "$PLAN" ] && arg="$COPIA"

  set -- "$@" "$arg"

  if [ "$NUM_WORKERS" -gt 0 ]; then
    case "$arg" in
      -Jescenario=*|-Jhost=*|-Jport=*)
        set -- "$@" "-G${arg#-J}"
        ;;
    esac

    if [ "$ANTERIOR" = "-q" ]; then
      FICHERO_ESCENARIO="$arg"
      set -- "$@" "-G$arg"
    fi
  fi

  ANTERIOR="$arg"
done

# Distributed JMeter - Continuous Ramp only.
if [ "$NUM_WORKERS" -gt 0 ]; then

  TOTAL=$(
    sed -n 's/^vusers=//p' "$FICHERO_ESCENARIO" |
    tr -d '\r '
  )

  POR_WORKER=$(( (TOTAL + NUM_WORKERS - 1) / NUM_WORKERS ))

  echo "Distributed mode: $NUM_WORKERS workers"

  set -- "$@" \
    -R "$WORKERS" \
    "-Gvusers=$POR_WORKER" \
    "-Djava.rmi.server.hostname=$POD_IP" \
    -Jclient.rmi.localport=60000 \
    -Jserver.rmi.ssl.disable=true
fi

if [ "$LOAD_MODE" = "steps" ]; then

  echo "Starting Step Load Test..."

  STEP_CONFIG="/steps-config/steps.properties"

  if [ ! -f "$STEP_CONFIG" ]; then
    echo "Step configuration not found."
    exit 2
  fi

  TARGET_HOST=""
  TARGET_PORT=""

  for arg in "$@"; do
    case "$arg" in
      -Jhost=*)
        TARGET_HOST="${arg#-Jhost=}"
        ;;
      -Jport=*)
        TARGET_PORT="${arg#-Jport=}"
        ;;
    esac
  done

  if [ -z "$TARGET_HOST" ] || [ -z "$TARGET_PORT" ]; then
    echo "Target host or port is missing."
    exit 2
  fi

  CLASSPATH="/opt/storm/classes:/opt/jmeter/bin/ApacheJMeter.jar:/opt/jmeter/lib/*:/opt/jmeter/lib/ext/*"

  java -Xms1g -Xmx2g \
    -Djmeter.home=/opt/jmeter \
    -Dtarget.host="$TARGET_HOST" \
    -Dtarget.port="$TARGET_PORT" \
    -Dresults.path="$JTL" \
    -cp "$CLASSPATH" \
    DynamicLoadController \
    "$COPIA" "$STEP_CONFIG" || {
      echo "Step Load Test failed."
      exit 2
    }

  if [ -s "$JTL" ]; then
    (
      cd "$RESULTADOS" || exit 2

      jmeter -g "$JTL" \
        -o "$RESULTADOS/informe" \
        -j "$RESULTADOS/jmeter-report.log" \
        -Jjmeter.reportgenerator.temp_dir=/tmp/informe
    ) || {
      echo "HTML report generation failed."
      exit 2
    }
  fi

else

  # Existing Continuous Ramp execution.
  jmeter "$@" || {
    echo "JMeter execution failed."
    exit 2
  }

fi


evaluar() {

  TIEMPOS=/tmp/tiempos.txt

  awk -F'\t' \
    -v max_err="$MAX_ERRORES_PCT" \
    -v tiempos="$TIEMPOS" '

    NR == 1 {
      for (i = 1; i <= NF; i++) {
        col[$i] = i
      }
      next
    }

    {
      op = $col["label"]
      ms = $col["elapsed"]

      n[op]++
      total++
      suma[op] += ms

      if ($col["success"] != "true") {
        if ($col["responseCode"] ~ /^4[0-9][0-9]$/) {
          rech[op]++
          rechazos++
        } else {
          err[op]++
          errores++
        }
      }

      print ms > tiempos
    }

    END {
      printf "=== RESULTADO DE LA PRUEBA ===\n"

      printf "%-40s %10s %16s %13s %10s\n", \
        "Operación", "Peticiones", \
        "Errores servidor", "Rechazos 4xx", "Media"

      for (op in n) {
        pct = 100 * err[op] / n[op]

        printf "%-40s %10d %15.2f%% %12.2f%% %8.0f ms%s\n", \
          op, n[op], pct, \
          100 * rech[op] / n[op], \
          suma[op] / n[op], \
          (pct > max_err ? "  <-- supera el límite" : "")

        if (pct > peor_pct) {
          peor_pct = pct
          peor_op = op
        }
      }

      printf "%-40s %10d %15.2f%% %12.2f%%\n", \
        "TOTAL", total, \
        100 * errores / total, \
        100 * rechazos / total

      printf "%.4f|%s\n", \
        peor_pct, peor_op > "/tmp/peor.txt"
    }
  ' "$JTL"

  P95=$(
    sort -n "$TIEMPOS" |
    awk '{
      v[NR] = $1
    }
    END {
      i = int(NR * 0.95 + 0.5)
      if (i < 1) i = 1
      print v[i]
    }'
  )

  PEOR_PCT=$(cut -d'|' -f1 /tmp/peor.txt)
  PEOR_OP=$(cut -d'|' -f2 /tmp/peor.txt)

  echo
  echo "=== CRITERIOS DE APROBADO ==="

  SUPERADA=si

  if awk \
    -v a="$PEOR_PCT" \
    -v b="$MAX_ERRORES_PCT" \
    'BEGIN { exit !(a <= b) }'
  then
    echo "[OK] Server errors below threshold."
  else
    echo "[FALLO] Server errors exceed threshold: $PEOR_OP"
    SUPERADA=no
  fi

  if [ "$P95" -le "$MAX_P95_MS" ]; then
    echo "[OK] P95: ${P95} ms"
  else
    echo "[FALLO] P95: ${P95} ms"
    SUPERADA=no
  fi

  echo

  if [ "$SUPERADA" = si ]; then
    echo "VEREDICTO: PRUEBA SUPERADA"
  else
    echo "VEREDICTO: PRUEBA NO SUPERADA"
  fi
}

# Do not evaluate an empty JTL.
if [ ! -s "$JTL" ]; then
  echo "VEREDICTO: PRUEBA NO SUPERADA (no JTL samples)" \
    > "$VEREDICTO"

  cat "$VEREDICTO"
  exit 2
fi


# Use Step Load thresholds for the final verdict.
if [ "$LOAD_MODE" = "steps" ]; then
  STEP_CONFIG="/steps-config/steps.properties"

  STEP_MAX_ERRORS=$(sed -n \
    's/^max_error_percent=//p' "$STEP_CONFIG")

  STEP_MAX_P95=$(sed -n \
    's/^max_p95_ms=//p' "$STEP_CONFIG")

  if [ -n "$STEP_MAX_ERRORS" ] &&
     [ -n "$STEP_MAX_P95" ]; then

    MAX_ERRORES_PCT="$STEP_MAX_ERRORS"
    MAX_P95_MS="$STEP_MAX_P95"
  fi
fi


evaluar > "$VEREDICTO"

# An automatically stopped test must not pass.

if [ -f "$RESULTADOS/abortada.txt" ]; then

  PARADA=$(cat "$RESULTADOS/abortada.txt")

  awk -v reason="$PARADA" '
    /^VEREDICTO: / {
      print "VEREDICTO: PRUEBA ABORTADA (" reason ")"
      next
    }
    { print }
  ' "$VEREDICTO" > "$VEREDICTO.tmp"

  mv "$VEREDICTO.tmp" "$VEREDICTO"

  echo
  cat "$VEREDICTO"

  exit 3
fi

echo
cat "$VEREDICTO"

grep -q "VEREDICTO: PRUEBA SUPERADA" "$VEREDICTO"
