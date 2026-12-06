#!/bin/sh
# Se ejecuta DENTRO del pod de JMeter (ver jmeter-job.yaml): lanza la prueba y
# después la evalúa con los criterios de aprobado. Si no los cumple, termina con
# error y el Job queda en estado Failed.
#
# Argumentos: los de jmeter. Variables de entorno:
#   RESULTADOS       carpeta de esta prueba (en el disco jmeter-resultados)
#   MAX_ERRORES_PCT  % máximo de errores del servidor de CADA operación  (criterios/)
#   MAX_P95_MS       el 95 % de todas las peticiones debe responder en menos de esto (ms)
#
# Dos tipos de respuesta fallida:
#   error del servidor  5xx o sin respuesta (app caída, conexión rechazada, timeout):
#                       es un fallo de la app y cuenta para el veredicto
#   rechazo (4xx)       la app rechaza la petición porque el usuario se equivoca (saldo
#                       insuficiente, datos inválidos...): es la app funcionando bien, se
#                       muestra como información pero no suspende la prueba
JTL="$RESULTADOS/resultados.jtl"
VEREDICTO="$RESULTADOS/veredicto.txt"
mkdir -p "$RESULTADOS"

# JMeter ejecuta una copia del plan (/test es de solo lectura) con los ajustes de abajo
PLAN=/test/plan.jmx
COPIA=/tmp/plan.jmx
# Los planes por escalones (--mode steps) llegan comprimidos (plan.jmx.gz): se descomprimen aquí
ORIGEN=$PLAN
if [ -f /test/plan.jmx.gz ]; then
  ORIGEN=/tmp/plan-original.jmx
  gunzip -c /test/plan.jmx.gz > "$ORIGEN"
fi
cp "$ORIGEN" "$COPIA"

# Si el plan no envía métricas a InfluxDB (los generados por 2-processing no lo hacen),
# se inserta el Backend Listener justo después del TestPlan.
if ! grep -q "<BackendListener" "$ORIGEN"; then
  echo "El plan no envía métricas a Grafana: se añade el Backend Listener (backend-listener.xml)."
  awk -v bloque=/scripts/backend-listener.xml '
    { print }
    tras_testplan && /<hashTree>/ {
      while ((getline linea < bloque) > 0) if (dentro || linea ~ /<BackendListener/) { dentro = 1; print linea }
      tras_testplan = 0
    }
    /<\/TestPlan>/ { tras_testplan = 1 }' "$ORIGEN" > "$COPIA"
fi

# Los planes de 2-processing esperan entre petición y petición la pausa observada en los
# logs (stormThinkMs). La propiedad factor_pausa del escenario la escala: 1 = pausas reales
# (por defecto), 0 = sin pausas, cada usuario aprieta al máximo (escenario rotura).
# Opcional (lo usa la calibración de dimensionar.sh): los primeros usuarios_rapidos usuarios de
# cada worker usan factor_rapido en vez de factor_pausa (pausas cortas), y el resto, factor_pausa.
if grep -q 'Long.parseLong(vars.get("stormThinkMs") ?: "0")' "$COPIA"; then
  sed -i 's|Long.parseLong(vars.get("stormThinkMs") ?: "0")|Math.round(Long.parseLong(vars.get("stormThinkMs") ?: "0") * Double.parseDouble(Integer.parseInt(props.getProperty("usuarios_rapidos", "0")) > ctx.getThreadNum() ? props.getProperty("factor_rapido", "1") : props.getProperty("factor_pausa", "1")))|' "$COPIA"
fi

# Modo distribuido: WORKERS trae las IPs de los workers separadas por comas (vacío = normal)
NUM_WORKERS=0
[ -n "$WORKERS" ] && NUM_WORKERS=$(echo "$WORKERS" | tr ',' '\n' | grep -c .)

# Mismos argumentos, pero con la copia en lugar del plan original.
# En modo distribuido, lo que va con -J o -q solo lo ve el master: el escenario, el host
# y el puerto se repiten con -G, que es lo que llega a los workers (la carga la generan ellos).
ANTERIOR=""
for arg in "$@"; do
  shift
  [ "$arg" = "$PLAN" ] && arg="$COPIA"
  set -- "$@" "$arg"
  if [ "$NUM_WORKERS" -gt 0 ]; then
    case "$arg" in
      -Jescenario=*|-Jhost=*|-Jport=*) set -- "$@" "-G${arg#-J}" ;;
    esac
    [ "$ANTERIOR" = "-q" ] && { FICHERO_ESCENARIO="$arg"; set -- "$@" "-G$arg"; }
  fi
  ANTERIOR="$arg"
done

if [ "$NUM_WORKERS" -gt 0 ] && [ "${LOAD_MODE:-ramp}" = steps ]; then
  # Escalones: el plan generado ya reparte los usuarios de cada escalón entre los workers.
  # Cada worker busca su IP (POD_IP) en storm.worker.ips para saber qué parte le toca.
  echo "Escalones en modo distribuido: $NUM_WORKERS workers ($WORKERS)"
  set -- "$@" -R "$WORKERS" "-Gstorm.worker.ips=$(printf '%s' "$WORKERS" | tr ',' ';')" \
    "-Djava.rmi.server.hostname=$POD_IP" -Jclient.rmi.localport=60000 -Jserver.rmi.ssl.disable=true
elif [ "$NUM_WORKERS" -gt 0 ]; then
  # Cada worker ejecuta el escenario entero: los usuarios del escenario son el total y se
  # reparten (redondeando hacia arriba) para que la carga sea la misma con 1 o con N workers.
  TOTAL=$(sed -n 's/^vusers=//p' "$FICHERO_ESCENARIO" | tr -d '\r ')
  POR_WORKER=$(( (TOTAL + NUM_WORKERS - 1) / NUM_WORKERS ))
  echo "Modo distribuido: $NUM_WORKERS workers ($WORKERS); $TOTAL usuarios en total, $POR_WORKER en cada uno."
  # -R: a quién mandar la prueba. El resto, igual que con los 3 PCs: la IP del master para
  # que los workers le devuelvan los resultados, puerto de vuelta fijo y RMI sin SSL.
  set -- "$@" -R "$WORKERS" "-Gvusers=$POR_WORKER" \
    "-Djava.rmi.server.hostname=$POD_IP" -Jclient.rmi.localport=60000 -Jserver.rmi.ssl.disable=true
fi

jmeter "$@" || { echo "JMeter ha terminado con error: no se puede evaluar la prueba."; exit 2; }
[ -s "$JTL" ] || { echo "La prueba no ha generado resultados."; exit 2; }

evaluar() {
  TIEMPOS=/tmp/tiempos.txt
  # El .jtl va separado por tabuladores; las columnas se buscan por nombre en la cabecera
  awk -F'\t' -v max_err="$MAX_ERRORES_PCT" -v tiempos="$TIEMPOS" '
    NR == 1 { for (i = 1; i <= NF; i++) col[$i] = i; next }
    {
      op = $col["label"]; ms = $col["elapsed"]
      n[op]++; total++; suma[op] += ms
      if ($col["success"] != "true") {
        if ($col["responseCode"] ~ /^4[0-9][0-9]$/) { rech[op]++; rechazos++ }
        else { err[op]++; errores++ }
      }
      print ms > tiempos
    }
    END {
      printf "=== RESULTADO DE LA PRUEBA ===\n"
      printf "%-40s %10s %16s %13s %10s\n", "Operación", "Peticiones", "Errores servidor", "Rechazos 4xx", "Media"
      for (op in n) {
        pct = 100 * err[op] / n[op]
        printf "%-40s %10d %15.2f%% %12.2f%% %8.0f ms%s\n", op, n[op], pct, 100 * rech[op] / n[op], suma[op] / n[op], (pct > max_err ? "  <-- supera el límite" : "")
        if (pct > peor_pct) { peor_pct = pct; peor_op = op }
      }
      printf "%-40s %10d %15.2f%% %12.2f%%\n", "TOTAL", total, 100 * errores / total, 100 * rechazos / total
      printf "(Errores servidor: 5xx o sin respuesta; cuentan para el veredicto. Rechazos 4xx: la app\n"
      printf " rechaza un error del usuario, como saldo insuficiente; es correcto y solo es informativo.)\n"
      # Para el veredicto: peor % de errores y la operación que lo tiene
      printf "%.4f|%s\n", peor_pct, peor_op > "/tmp/peor.txt"
    }' "$JTL"

  P95=$(sort -n "$TIEMPOS" | awk '{ v[NR] = $1 } END { i = int(NR * 0.95 + 0.5); if (i < 1) i = 1; print v[i] }')
  PEOR_PCT=$(cut -d'|' -f1 /tmp/peor.txt)
  PEOR_OP=$(cut -d'|' -f2 /tmp/peor.txt)

  echo
  echo "=== CRITERIOS DE APROBADO ==="
  SUPERADA=si
  if awk -v a="$PEOR_PCT" -v b="$MAX_ERRORES_PCT" 'BEGIN { exit !(a <= b) }'; then
    printf "[OK]    Errores del servidor: ninguna operación pasa del %s %% (la peor: %.2f %%)\n" "$MAX_ERRORES_PCT" "$PEOR_PCT"
  else
    printf "[FALLO] Errores del servidor: \"%s\" tiene un %.2f %%, el máximo es %s %%\n" "$PEOR_OP" "$PEOR_PCT" "$MAX_ERRORES_PCT"
    SUPERADA=no
  fi
  if [ "$P95" -le "$MAX_P95_MS" ]; then
    echo "[OK]    Tiempo: el 95 % de las peticiones responde en ${P95} ms o menos (máximo ${MAX_P95_MS} ms)"
  else
    echo "[FALLO] Tiempo: el 95 % de las peticiones tarda hasta ${P95} ms, el máximo es ${MAX_P95_MS} ms"
    SUPERADA=no
  fi

  echo
  if [ "$SUPERADA" = si ]; then
    echo "VEREDICTO: PRUEBA SUPERADA"
  else
    echo "VEREDICTO: PRUEBA NO SUPERADA"
  fi
}

# La evaluación se guarda junto a los resultados y se muestra en el log del pod
evaluar > "$VEREDICTO"
# Prueba parada a mano, con el botón rojo o por una alerta: quien la para deja abortada.txt.
# Se evalúa lo que dio tiempo a medir, pero no cuenta como superada porque no se completó.
if [ -f "$RESULTADOS/abortada.txt" ]; then
  PARADA=$(cat "$RESULTADOS/abortada.txt")
  sed -i "s/^VEREDICTO: .*/VEREDICTO: PRUEBA ABORTADA (parada $PARADA)/" "$VEREDICTO"
fi
echo
cat "$VEREDICTO"
grep -q "VEREDICTO: PRUEBA SUPERADA" "$VEREDICTO"
