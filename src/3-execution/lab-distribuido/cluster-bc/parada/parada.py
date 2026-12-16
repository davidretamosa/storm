"""Stop service (the red button) + metrics-based autostop.

Receives POST /parar (stop) and stops the JMeter test running in the namespace.
The stop escalates level by level until the test ends:

  0. abortada.txt  leaves the note ejecutar-y-evaluar.sh reads (verdict ABORTED)
  1. shutdown.sh   graceful stop: in-flight samples finish and the report is generated
  2. stoptest.sh   immediate stop, if the graceful one does not finish in time
  3. delete the Job last resort: the HTML report may not get generated

AUTOSTOP (autoparada): a watcher (background thread) measures the test every few seconds and, if
an active criterion is breached in a sustained way, it triggers that same escalation with a
reason that starts with "auto" (that is how it is told apart in /estado and in the verdict).
It comes DISABLED by default: without AUTOPARADA=1 the service behaves as before.

Where the measurements come from:
  InfluxDB (jmeter db)    throughput, latencies (mean, p95, p99) and % of failed requests:
                          the same as Grafana shows (written by JMeter's Backend Listener)
  resultados.jtl          % of server errors (5xx or no response), read from the JMeter pod.
                          Influx does not store the HTTP code, and without it the 5xx cannot be
                          told apart from the 4xx rejects, which do not count for the verdict
  Kubernetes API          restarts and status of the pods of the app under test
  Prometheus              only for custom criteria (CRITERIOS_EXTRA)

Available criteria (you choose which ones and with what threshold):
  errores_servidor   % of server errors: 5xx or no response, like the verdict           [5 %]
  errores_5xx        % of 5xx responses only                                            [5 %]
  errores_no_http    % of timeouts and connection errors (no HTTP code)                 [5 %]
  errores_total      % of failed requests according to JMeter; may include the 4xx      [20 %]
  latencia_p95       95th percentile latency, in ms                                     [1000]
  latencia_p99       99th percentile latency, in ms                                     [3000]
  latencia_media     mean latency, in ms                                                [500]
  caida_throughput   current rps as % of the peak reached; stops if it drops below that % [50 %]
  duracion_max       maximum test seconds                                               [3600]
  reinicios_pods     container restarts of the app under test during the test           [0]
  pods_no_listos     pods of the app under test that are not Ready                      [0]
  (the last two only exist if APP_SELECTOR is defined)
  + the ones you define with CRITERIOS_EXTRA (PromQL or InfluxQL query).

Endpoints:
  POST /parar       starts the stop and answers right away (202); the escalation continues in the background.
                    Optional reason: ?motivo=...  or JSON body {"motivo": "..."}
  POST /parar-fuerte  marks the test as aborted, deletes the Job and force-deletes the pod.
                      It does not wait for shutdown.sh; the final HTML report may be lost.
  GET  /estado      where the stop is and whether a test is running (includes autostop)
  GET  /autoparada  current configuration, latest measured values and available criteria
  POST /autoparada  changes the configuration on the fly (for example, right before launching):
                    {"activa": true, "gracia": 60, "sostenido": 30,
                     "criterios": {"errores_servidor": 5, "latencia_p95": 800}}
                    "criterios" REPLACES the active ones; a null threshold uses the default.
  GET  /healthz     Kubernetes probe

Environment variables (all optional):
  NS               namespace of the test (filled in automatically in Kubernetes) [lab-jmeter]
  ESPERA_SHUTDOWN  seconds to wait after shutdown.sh before escalating            [45]
  ESPERA_STOPTEST  seconds to wait after stoptest.sh before deleting the Job      [20]
  TOKEN            if defined, POST /parar and POST /autoparada require "Authorization: Bearer <TOKEN>"
  CORS_ORIGEN      Grafana origin(s), comma-separated, if the button calls from the browser

  AUTOPARADA              1 to enable autostop                                   [0]
  AUTOPARADA_CRITERIOS    "name=threshold,name=threshold" (threshold optional)   [errores_servidor,latencia_p95]
  AUTOPARADA_GRACIA       initial seconds without evaluating (startup / ramp-up) [60]
  AUTOPARADA_SOSTENIDO    consecutive seconds in breach before stopping          [30]
  AUTOPARADA_INTERVALO    how often (seconds) it measures                        [5]
  AUTOPARADA_VENTANA      seconds back that each measurement covers              [30]
  MIN_RPS                 below this traffic the Influx % are not evaluated       [1]
  MIN_MUESTRAS            minimum requests in the window to evaluate the .jtl %  [30]
  INFLUX_URL / INFLUX_DB  InfluxDB with the JMeter metrics                       [http://influxdb:8086 / jmeter]
  JTL                     path of the .jtl inside the JMeter pod                 [$RESULTADOS/resultados.jtl]
  JTL_LINEAS              how many trailing lines of the .jtl are read each time [10000]
  APP_NS / APP_SELECTOR   where the pods of the app under test are (e.g. app=objetivo)
  PROM_URL                Prometheus, only for custom criteria                   [http://prometheus:9090]
  CRITERIOS_EXTRA         JSON: {"cpu_app": {"query": "...", "fuente": "prometheus", "op": ">",
                                              "umbral": 90, "desc": "app CPU", "unidad": "%"}}
                          ("fuente": "prometheus" by default, or "influx"; the query must
                          return a single value)

Locally (with your kubeconfig):  pip install kubernetes  and  python parada.py
"""
import copy
import csv
import hmac
import json
import math
import os
import re
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode

from kubernetes import client, config
from kubernetes.client.rest import ApiException
from kubernetes.stream import stream

NS = os.environ.get("NS", "lab-jmeter")
ETIQUETA_POD = os.environ.get("ETIQUETA_POD", "app=jmeter")    # the master pod (the Job's)
CONTENEDOR = os.environ.get("CONTENEDOR", "jmeter")
JOB = os.environ.get("JOB", "jmeter")
WORKERS = os.environ.get("WORKERS", "jmeter-worker")            # workers Deployment
JMETER_BIN = os.environ.get("JMETER_BIN", "/opt/jmeter/bin")
ESPERA_SHUTDOWN = int(os.environ.get("ESPERA_SHUTDOWN", "45"))
ESPERA_STOPTEST = int(os.environ.get("ESPERA_STOPTEST", "20"))
PUERTO = int(os.environ.get("PUERTO", "8080"))
TOKEN = os.environ.get("TOKEN", "")
CORS_ORIGENES = {
    origen.strip() for origen in os.environ.get("CORS_ORIGEN", "").split(",") if origen.strip()
}
MOTIVO_DEFECTO = "red button"

# --- autostop
INFLUX_URL = os.environ.get("INFLUX_URL", "http://influxdb:8086")
INFLUX_DB = os.environ.get("INFLUX_DB", "jmeter")
PROM_URL = os.environ.get("PROM_URL", "http://prometheus:9090")
JTL = os.environ.get("JTL", "$RESULTADOS/resultados.jtl")      # inside the JMeter pod
JTL_LINEAS = int(os.environ.get("JTL_LINEAS", "10000"))
VENTANA = int(os.environ.get("AUTOPARADA_VENTANA", "30"))
INTERVALO = float(os.environ.get("AUTOPARADA_INTERVALO", "5"))
MIN_RPS = float(os.environ.get("MIN_RPS", "1"))
MIN_MUESTRAS = int(os.environ.get("MIN_MUESTRAS", "30"))
APP_NS = os.environ.get("APP_NS", NS)
APP_SELECTOR = os.environ.get("APP_SELECTOR", "")               # e.g. app=objetivo

try:
    config.load_incluster_config()      # inside the cluster
except config.ConfigException:
    config.load_kube_config()           # locally
v1 = client.CoreV1Api()
# stream() temporarily replaces the request method of the client it is given: a separate
# one is used so it does not affect the queries other threads make at the same time
v1_exec = client.CoreV1Api(client.ApiClient())
batch = client.BatchV1Api()
apps = client.AppsV1Api()

lock = threading.Lock()
parada = {"estado": "inactiva"}         # inactiva | parando | terminada | fallida


def ahora():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def log(**campos):
    print(json.dumps({"ts": ahora(), **campos}, ensure_ascii=False), flush=True)


# ---------------------------------------------------------------- Kubernetes

def pod_en_marcha():
    """Name of the JMeter master pod if it is running; None if there is none."""
    for p in v1.list_namespaced_pod(NS, label_selector=ETIQUETA_POD).items:
        if p.status.phase == "Running" and p.metadata.deletion_timestamp is None:
            return p.metadata.name
    return None


def job_activo():
    """True if the Job exists and has active pods (for example, still starting)."""
    try:
        return (batch.read_namespaced_job(JOB, NS).status.active or 0) > 0
    except ApiException as e:
        if e.status == 404:
            return False
        raise


def termino(pod):
    """True when the pod is no longer running (it finished or no longer exists)."""
    try:
        recurso = v1.read_namespaced_pod(pod, NS)
        return (recurso.metadata.deletion_timestamp is not None
                or recurso.status.phase in ("Succeeded", "Failed"))
    except ApiException as e:
        if e.status == 404:
            return True
        raise


def esperar_fin(pod, segundos):
    limite = time.time() + segundos
    while time.time() < limite:
        if termino(pod):
            return True
        time.sleep(2)
    return termino(pod)


def intentar(pod, comando):
    """Runs a command inside the pod. If it fails (e.g. the pod has just finished) it logs it
    and carries on: what matters is whether the test ends, and esperar_fin() checks that."""
    try:
        return stream(v1_exec.connect_get_namespaced_pod_exec, pod, NS, container=CONTENEDOR,
                      command=comando, stderr=True, stdin=False, stdout=True, tty=False)
    except Exception as e:                      # noqa: BLE001
        log(evento="exec_fallo", comando=comando[0], error=repr(e))


def borrar_job():
    try:
        batch.delete_namespaced_job(JOB, NS, propagation_policy="Background")
    except ApiException as e:
        if e.status != 404:
            raise


def matar_pod(pod):
    try:
        v1.delete_namespaced_pod(pod, NS, grace_period_seconds=0)
    except ApiException as e:
        if e.status != 404:
            raise


def apagar_workers():
    """lanzar-prueba.sh shuts them down at the end, but if the Job was deleted by force or the test
    was launched from somewhere else they could stay on."""
    try:
        apps.patch_namespaced_deployment_scale(WORKERS, NS, {"spec": {"replicas": 0}})
    except ApiException as e:
        if e.status != 404:
            log(evento="workers_fallo", error=repr(e))


# ---------------------------------------------------------------- the stop

def limpiar(motivo):
    """The reason ends up inside a sed (ejecutar-y-evaluar.sh): /, & and \\ and other
    symbols that would break it are removed, and its length is limited."""
    motivo = re.sub(r"[^\w .,:;()-]", "", motivo or "").strip()[:60]
    return motivo or MOTIVO_DEFECTO


def nivel(n, texto):
    with lock:
        parada.update(nivel=n, detalle=texto)
    log(evento="nivel", nivel=n, detalle=texto)


def modo_fuerte():
    with lock:
        return parada.get("modo") == "fuerte"


def escalera(motivo, fuerte=False, pod=None):
    try:
        pod = pod or pod_en_marcha()
        if fuerte:
            if pod:
                with lock:
                    parada["pod"] = pod
                nivel(0, "marking the test as aborted in the background")
                threading.Thread(
                    target=intentar,
                    args=(pod, ["sh", "-c", 'printf "%s\\n" "$0" > "$RESULTADOS/abortada.txt"', motivo]),
                    name="marca-prueba-abortada",
                    daemon=True,
                ).start()

            nivel(3, "deleting Job and pod and shutting down workers")
            fallos = []
            try:
                borrar_job()
            except Exception as e:
                log(evento="parada_fuerte_fallo", recurso="job", error=repr(e))
                fallos.append("job")

            tareas = {"workers": apagar_workers}
            if pod:
                tareas["pod"] = lambda: matar_pod(pod)
            with ThreadPoolExecutor(max_workers=len(tareas)) as executor:
                pendientes = {executor.submit(tarea): nombre for nombre, tarea in tareas.items()}
                for futuro, nombre in pendientes.items():
                    try:
                        futuro.result()
                    except Exception as e:
                        log(evento="parada_fuerte_fallo", recurso=nombre, error=repr(e))
                        fallos.append(nombre)
            if fallos:
                raise RuntimeError("emergency stop failed for: " + ", ".join(fallos))
            final("terminada", "the test has been stopped by force")
            return

        if pod:
            with lock:
                parada["pod"] = pod
            nivel(0, "writing abortada.txt")
            intentar(pod, ["sh", "-c", 'printf "%s\\n" "$0" > "$RESULTADOS/abortada.txt"', motivo])
            if modo_fuerte():
                return
            nivel(1, "shutdown: graceful stop")
            intentar(pod, [f"{JMETER_BIN}/shutdown.sh"])
            if not esperar_fin(pod, ESPERA_SHUTDOWN):
                if modo_fuerte():
                    return
                nivel(2, "stoptest: immediate stop")
                intentar(pod, [f"{JMETER_BIN}/stoptest.sh"])
                if not esperar_fin(pod, ESPERA_STOPTEST):
                    if modo_fuerte():
                        return
                    nivel(3, "deleting the Job")
                    borrar_job()
        else:                                   # the pod has not started yet: there is nothing to stop
            nivel(3, "the pod is not running: deleting the Job")
            borrar_job()
        if modo_fuerte():
            return
        apagar_workers()
        final("terminada", "the test has finished")
    except Exception as e:                      # noqa: BLE001
        log(evento="error", error=repr(e))
        final("fallida", repr(e))


def final(estado, detalle):
    with lock:
        parada.update(estado=estado, detalle=detalle, hasta=ahora())
    log(evento="fin", estado=estado, detalle=detalle)


def iniciar(motivo, fuerte=False):
    """Starts the stop. Returns (HTTP code, response)."""
    pod = pod_en_marcha()
    en_marcha = bool(pod or job_activo())
    with lock:
        if parada["estado"] == "parando":
            if not fuerte or parada.get("modo") == "fuerte":
                return 202, dict(parada)
            parada.update(modo="fuerte", motivo=motivo, detalle="starting emergency stop")
        else:
            if not en_marcha:
                return 409, {"estado": "sin_prueba", "detalle": "no test is running"}
            parada.clear()
            parada.update(estado="parando", nivel=0, motivo=motivo,
                          modo="fuerte" if fuerte else "ordenada",
                          desde=ahora(), detalle="starting")
        respuesta = dict(parada)
    log(evento="parar", motivo=motivo, modo="fuerte" if fuerte else "ordenada")
    threading.Thread(target=escalera, args=(motivo, fuerte, pod), daemon=True).start()
    return 202, respuesta


def estado():
    with lock:
        info = dict(parada)
    prueba_en_marcha = bool(pod_en_marcha() or job_activo())
    info["prueba_en_marcha"] = prueba_en_marcha
    if prueba_en_marcha and info["estado"] != "parando":
        info = {
            "estado": "activa",
            "detalle": "a JMeter test is running",
            "prueba_en_marcha": True,
        }
    info["autoparada"] = vista_auto()
    return info


# ---------------------------------------------------------------- autostop: measurements

def pedir_json(url):
    with urllib.request.urlopen(url, timeout=5) as r:
        return json.load(r)


def consultar_prometheus(consulta_promql):
    """Value (float) of an instant PromQL query; None if there is no data (or it is NaN)."""
    url = f"{PROM_URL}/api/v1/query?{urlencode({'query': consulta_promql})}"
    resultado = pedir_json(url)["data"]["result"]
    if not resultado:
        return None
    valor = float(resultado[0]["value"][1])
    return None if math.isnan(valor) else valor


def consultar_influx(consulta_influxql):
    """Rows [[time_ms, value, ...], ...] of an InfluxQL query; [] if there is no data."""
    url = f"{INFLUX_URL}/query?{urlencode({'db': INFLUX_DB, 'q': consulta_influxql, 'epoch': 'ms'})}"
    resultado = pedir_json(url)["results"][0]
    if "error" in resultado:
        raise RuntimeError(resultado["error"])
    series = resultado.get("series") or []
    return series[0]["values"] if series else []


def influx_escalar(consulta_influxql):
    filas = consultar_influx(consulta_influxql)
    if not filas or filas[0][1] is None:
        return None
    return float(filas[0][1])


def donde(statut="all"):
    """JMeter Backend Listener filter: the aggregated row of all operations
    (transaction = all), with or without errors (statut = all | ok | ko), in the window."""
    return ('"transaction" = \'all\' AND "statut" = \'' + statut
            + '\' AND time > now() - ' + str(VENTANA) + "s")


def influx_agregado(funcion, campo, statut="all"):
    return influx_escalar(f'SELECT {funcion}("{campo}") FROM "jmeter" WHERE {donde(statut)}')


def influx_medida(funcion, campo):
    return lambda ctx: influx_agregado(funcion, campo)


def medir_rps(ctx):
    """Requests per second: the listener writes one 'count' per interval; all of them are added
    except the first and divided by the time between the first and the last."""
    filas = consultar_influx('SELECT "count" FROM "jmeter" WHERE ' + donde())
    if len(filas) < 2:
        return None
    segundos = (filas[-1][0] - filas[0][0]) / 1000
    if segundos <= 0:
        return None
    return sum(f[1] or 0 for f in filas[1:]) / segundos


def medir_errores_total(ctx):
    total = influx_agregado("sum", "count")
    if not total:
        return None
    errores = influx_agregado("sum", "countError", "ko") or 0.0
    return 100.0 * errores / total


# Default columns of JMeter's .jtl, in case the file has no header
COLUMNAS_JTL = ["timeStamp", "elapsed", "label", "responseCode", "responseMessage", "threadName",
                "dataType", "success", "failureMessage", "bytes", "sentBytes", "grpThreads",
                "allThreads", "URL", "Latency", "IdleTime", "Connect"]


def leer_jtl(pod):
    """Response codes of the requests in the last VENTANA seconds of the .jtl that
    JMeter writes in the pod. If it fails (does not exist, cannot be read) it raises an exception."""
    orden = f'f="{JTL}"; head -n 1 "$f"; tail -n {JTL_LINEAS} "$f"'
    salida = stream(v1_exec.connect_get_namespaced_pod_exec, pod, NS, container=CONTENEDOR,
                    command=["sh", "-c", orden], stderr=False, stdin=False, stdout=True, tty=False)
    lineas = (salida or "").splitlines()
    if not lineas:
        raise RuntimeError(f"could not read {JTL} in pod {pod}")
    sep = "\t" if "\t" in lineas[0] else ","
    cabecera = next(csv.reader([lineas[0]], delimiter=sep))
    if "timeStamp" in cabecera:
        columnas, filas = cabecera, lineas[1:]
    else:                                       # no header: default columns
        columnas, filas = COLUMNAS_JTL, lineas
    if "timeStamp" not in columnas or "responseCode" not in columnas:
        raise RuntimeError(f"the .jtl has no timeStamp and responseCode: {columnas}")
    i_ts, i_cod = columnas.index("timeStamp"), columnas.index("responseCode")
    desde = (time.time() - VENTANA) * 1000
    codigos = []
    for fila in csv.reader(filas, delimiter=sep):
        try:
            if int(fila[i_ts]) >= desde:
                codigos.append(fila[i_cod])
        except (ValueError, IndexError):
            continue                            # repeated header, half-written last line...
    return codigos


def pct_jtl(tipo):
    """% of requests in the window that are: '5xx', 'no_http' (no HTTP code: timeout,
    connection refused...) or 'servidor' (both, the verdict's definition)."""
    def es_http(codigo):
        return re.fullmatch(r"\d{3}", codigo) is not None

    def medir(ctx):
        if "jtl" not in ctx:                    # a single read per cycle, shared
            ctx["jtl"] = medir_seguro("jtl", leer_jtl, ctx["pod"])
        codigos = ctx["jtl"]
        if codigos is None or len(codigos) < MIN_MUESTRAS:
            return None
        if tipo == "5xx":
            malos = sum(1 for c in codigos if c.startswith("5"))
        elif tipo == "no_http":
            malos = sum(1 for c in codigos if not es_http(c))
        else:
            malos = sum(1 for c in codigos if c.startswith("5") or not es_http(c))
        return 100.0 * malos / len(codigos)
    return medir


def pods_app():
    """Pods of the app under test; None if APP_SELECTOR has not been configured."""
    if not APP_SELECTOR:
        return None
    return v1.list_namespaced_pod(APP_NS, label_selector=APP_SELECTOR).items


def total_reinicios():
    pods = pods_app()
    if pods is None:
        return None
    return sum(cs.restart_count for p in pods for cs in (p.status.container_statuses or []))


def medir_reinicios(ctx):
    actual = total_reinicios()
    if actual is None or ctx.get("reinicios_base") is None:
        return None
    return max(0, actual - ctx["reinicios_base"])    # only the ones that happened during the test


def medir_pods_no_listos(ctx):
    pods = pods_app()
    if pods is None:
        return None

    def listo(p):
        return any(c.type == "Ready" and c.status == "True" for c in (p.status.conditions or []))

    return sum(1 for p in pods if not listo(p))


def medir_caida(ctx):
    """Current rps as % of the test's peak. Careful: a test with a deliberate ramp-down
    will also trigger it; in that case do not enable this criterion."""
    if ctx.get("rps") is None or ctx["pico_rps"] < MIN_RPS:
        return None
    return 100.0 * ctx["rps"] / ctx["pico_rps"]


def medir_duracion(ctx):
    return time.time() - ctx["inicio"]


def criterio(desc, unidad, op, umbral, medir, trafico=False):
    """op: '>' (stops if the value exceeds the threshold) or '<' (stops if it drops below).
    trafico=True: only evaluated if there is at least MIN_RPS (a % with 2 requests means nothing)."""
    return {"desc": desc, "unidad": unidad, "op": op, "umbral": float(umbral),
            "medir": medir, "trafico": trafico}


CATALOGO = {
    "errores_servidor": criterio("% of server errors: 5xx or no response (like the verdict)",
                                 "%", ">", 5, pct_jtl("servidor")),
    "errores_5xx": criterio("% of 5xx responses", "%", ">", 5, pct_jtl("5xx")),
    "errores_no_http": criterio("% of timeouts and connection errors (no HTTP code)",
                                "%", ">", 5, pct_jtl("no_http")),
    "errores_total": criterio("% of failed requests according to JMeter (may include the 4xx)",
                              "%", ">", 20, medir_errores_total, True),
    "latencia_p95": criterio("p95 latency", "ms", ">", 1000, influx_medida("mean", "pct95.0"), True),
    "latencia_p99": criterio("p99 latency", "ms", ">", 3000, influx_medida("mean", "pct99.0"), True),
    "latencia_media": criterio("mean latency", "ms", ">", 500, influx_medida("mean", "avg"), True),
    "caida_throughput": criterio("current rps as % of the peak", "%", "<", 50, medir_caida),
    "duracion_max": criterio("maximum test duration", "s", ">", 3600, medir_duracion),
}
if APP_SELECTOR:
    CATALOGO["reinicios_pods"] = criterio("restarts of the app under test", "", ">", 0, medir_reinicios)
    CATALOGO["pods_no_listos"] = criterio("pods of the app under test not Ready", "", ">", 0, medir_pods_no_listos)


def medida_extra(c):
    consultar = influx_escalar if c.get("fuente") == "influx" else consultar_prometheus
    return lambda ctx, q=c["query"]: consultar(q)


try:
    for _nombre, _c in json.loads(os.environ.get("CRITERIOS_EXTRA") or "{}").items():
        CATALOGO[_nombre] = criterio(
            _c.get("desc", _nombre), _c.get("unidad", ""), _c.get("op", ">"),
            _c.get("umbral", 0), medida_extra(_c), bool(_c.get("trafico", False)))
except (ValueError, KeyError, AttributeError, TypeError) as _e:
    log(evento="criterios_extra_invalidos", error=repr(_e))


# ---------------------------------------------------------------- autostop: configuration

def parsear_criterios(texto):
    """'errores_5xx=5,latencia_p95=800,duracion_max' -> {'errores_5xx': 5.0, ...}
    Without '=threshold' the criterion's default threshold is used."""
    resultado = {}
    for trozo in (texto or "").split(","):
        if not trozo.strip():
            continue
        nombre, _, valor = trozo.partition("=")
        nombre = nombre.strip()
        if nombre not in CATALOGO:
            log(evento="criterio_desconocido", nombre=nombre, disponibles=sorted(CATALOGO))
            continue
        try:
            resultado[nombre] = float(valor) if valor.strip() else CATALOGO[nombre]["umbral"]
        except ValueError:
            log(evento="umbral_invalido", nombre=nombre, valor=valor)
    return resultado


auto_cfg = {
    "activa": os.environ.get("AUTOPARADA", "0").strip().lower() in ("1", "true", "si", "sí", "on"),
    "gracia": int(os.environ.get("AUTOPARADA_GRACIA", "60")),
    "sostenido": int(os.environ.get("AUTOPARADA_SOSTENIDO", "30")),
    "criterios": parsear_criterios(
        os.environ.get("AUTOPARADA_CRITERIOS", "errores_servidor,latencia_p95")),
}
auto_est = {"valores": {}, "evaluado": None, "disparo": None}


def vista_auto():
    with lock:
        return copy.deepcopy({"config": auto_cfg, **auto_est})


def catalogo_publico():
    return {n: {"desc": c["desc"], "condicion": f'stops if {c["op"]} threshold', "unidad": c["unidad"],
                "umbral_defecto": c["umbral"]} for n, c in CATALOGO.items()}


def configurar_auto(datos):
    """Changes the configuration on the fly. Returns (HTTP code, response)."""
    if not isinstance(datos, dict):
        return 400, {"error": "the body must be a JSON object"}
    nuevo = {}
    try:
        if "activa" in datos:
            nuevo["activa"] = bool(datos["activa"])
        for campo in ("gracia", "sostenido"):
            if campo in datos:
                nuevo[campo] = max(0, int(datos[campo]))
        if "criterios" in datos:
            if not isinstance(datos["criterios"], dict):
                raise ValueError("criterios must be an object {name: threshold}")
            criterios = {}
            for nombre, umbral in datos["criterios"].items():
                if nombre not in CATALOGO:
                    raise ValueError(f"unknown criterion: {nombre}")
                criterios[nombre] = CATALOGO[nombre]["umbral"] if umbral is None else float(umbral)
                if criterios[nombre] < 0:
                    raise ValueError(f"negative threshold in {nombre}")
            nuevo["criterios"] = criterios
    except (ValueError, TypeError) as e:
        return 400, {"error": str(e), "criterios_disponibles": sorted(CATALOGO)}
    with lock:
        auto_cfg.update(nuevo)
    log(evento="autoparada_config", **nuevo)
    return 200, {**vista_auto(), "criterios_disponibles": catalogo_publico()}


# ---------------------------------------------------------------- autostop: watcher

_fallando = set()


def medir_seguro(clave, funcion, *args):
    """If the measurement fails (Prometheus down, etc.) it returns None: a monitoring failure
    NEVER stops the test. The failure is only logged the first time, so as not to flood the log."""
    try:
        valor = funcion(*args)
        _fallando.discard(clave)
        return valor
    except Exception as e:                      # noqa: BLE001
        if clave not in _fallando:
            _fallando.add(clave)
            log(evento="medida_fallo", criterio=clave, error=repr(e))
        return None


def incumple(valor, op, umbral):
    return valor is not None and (valor > umbral if op == ">" else valor < umbral)


def disparar(nombre, valor, umbral):
    c = CATALOGO[nombre]
    # limpiar() removes < > % =, so the reason is written with words
    motivo = limpiar(f"auto {nombre} {valor:.1f} {'above' if c['op'] == '>' else 'below'} {umbral:g}")
    codigo, _ = iniciar(motivo)
    with lock:
        auto_est["disparo"] = {"criterio": nombre, "valor": round(valor, 2), "umbral": umbral,
                               "cuando": ahora(), "http": codigo}
    log(evento="autoparada", criterio=nombre, valor=valor, umbral=umbral, codigo=codigo)


def vigilante():
    ctx = None              # state of the running test; None if there is none
    seguidos = {}           # criterion -> consecutive seconds in breach
    while True:
        time.sleep(INTERVALO)
        try:
            pod = pod_en_marcha()
            if not pod:
                ctx = None
                seguidos.clear()
                with lock:
                    auto_est.update(valores={}, evaluado=None)
                continue
            if ctx is None:                     # a new test starts
                ctx = {"inicio": time.time(), "pico_rps": 0.0, "rps": None,
                       "reinicios_base": medir_seguro("reinicios_base", total_reinicios)}
                with lock:
                    auto_est.update(valores={}, evaluado=None, disparo=None)
            ctx["pod"] = pod
            ctx.pop("jtl", None)                # the .jtl read is renewed every cycle
            with lock:
                cfg = copy.deepcopy(auto_cfg)
                parando = parada.get("estado") == "parando"
            if not cfg["activa"] or parando or not cfg["criterios"]:
                continue
            if time.time() - ctx["inicio"] < cfg["gracia"]:
                continue                        # startup and ramp-up: not evaluated yet

            ctx["rps"] = medir_seguro("rps", medir_rps, ctx)
            if ctx["rps"] is not None:
                ctx["pico_rps"] = max(ctx["pico_rps"], ctx["rps"])

            valores = {}
            for nombre, umbral in cfg["criterios"].items():
                c = CATALOGO[nombre]
                valor = None
                if not c["trafico"] or (ctx["rps"] or 0) >= MIN_RPS:
                    valor = medir_seguro(nombre, c["medir"], ctx)
                valores[nombre] = None if valor is None else round(valor, 2)
                if incumple(valor, c["op"], umbral):
                    seguidos[nombre] = seguidos.get(nombre, 0) + INTERVALO
                else:
                    seguidos[nombre] = 0
            for nombre in [n for n in seguidos if n not in cfg["criterios"]]:
                del seguidos[nombre]

            with lock:
                auto_est.update(valores=valores, evaluado=ahora())

            for nombre, segundos in seguidos.items():
                if segundos > 0 and segundos >= cfg["sostenido"]:
                    disparar(nombre, valores[nombre], cfg["criterios"][nombre])
                    seguidos.clear()
                    break
        except Exception as e:                  # noqa: BLE001  the watcher must not die
            log(evento="vigilante_error", error=repr(e))


# ---------------------------------------------------------------- HTTP

class Parada(BaseHTTPRequestHandler):

    def cabeceras_cors(self):
        origen = self.headers.get("Origin")
        if origen and origen in CORS_ORIGENES:
            self.send_header("Access-Control-Allow-Origin", origen)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            # Accept whatever headers the browser asks for: Grafana adds its own
            # (e.g. X-Grafana-Device-Id in Grafana 11) and if one is missing, it blocks the button.
            # The origin is already restricted to CORS_ORIGEN.
            self.send_header("Access-Control-Allow-Headers",
                             self.headers.get("Access-Control-Request-Headers")
                             or "Content-Type, Authorization, X-Grafana-Action")

    def responder(self, codigo, datos):
        cuerpo = json.dumps(datos, ensure_ascii=False).encode()
        self.send_response(codigo)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(cuerpo)))
        self.cabeceras_cors()
        self.end_headers()
        self.wfile.write(cuerpo)

    def autorizado(self):
        return not TOKEN or hmac.compare_digest(self.headers.get("Authorization", ""),
                                                f"Bearer {TOKEN}")

    def leer_json(self):
        """JSON body as a dict ({} if there is no body); None if it is not a valid JSON object."""
        largo = int(self.headers.get("Content-Length") or 0)
        if not largo:
            return {}
        try:
            datos = json.loads(self.rfile.read(largo))
        except ValueError:
            return None
        return datos if isinstance(datos, dict) else None

    def do_OPTIONS(self):                       # browser preflight request
        self.send_response(204)
        self.cabeceras_cors()
        self.end_headers()

    def do_GET(self):
        try:
            ruta = self.path.split("?")[0]
            if ruta == "/healthz":
                return self.responder(200, {"ok": True})
            if ruta == "/estado":
                return self.responder(200, estado())
            if ruta == "/autoparada":
                return self.responder(200, {**vista_auto(), "criterios_disponibles": catalogo_publico()})
            self.responder(404, {"error": "not found"})
        except Exception as e:                  # noqa: BLE001
            self.responder(500, {"error": repr(e)})

    def do_POST(self):
        try:
            ruta, _, query = self.path.partition("?")
            if ruta not in ("/parar", "/parar-fuerte", "/autoparada"):
                return self.responder(404, {"error": "not found"})
            if not self.autorizado():
                return self.responder(401, {"error": "token missing"})
            if ruta == "/autoparada":
                codigo, respuesta = configurar_auto(self.leer_json())
                return self.responder(codigo, respuesta)
            motivo = parse_qs(query).get("motivo", [""])[0]
            if not motivo:
                motivo = str((self.leer_json() or {}).get("motivo", ""))
            codigo, respuesta = iniciar(limpiar(motivo), fuerte=ruta == "/parar-fuerte")
            self.responder(codigo, respuesta)
        except Exception as e:                  # noqa: BLE001
            log(evento="error", error=repr(e))
            self.responder(500, {"error": repr(e)})

    def log_message(self, formato, *args):
        log(evento="http", peticion=formato % args)


if __name__ == "__main__":
    log(evento="inicio", namespace=NS, puerto=PUERTO,
        autoparada=auto_cfg["activa"], criterios=auto_cfg["criterios"])
    threading.Thread(target=vigilante, daemon=True).start()
    ThreadingHTTPServer(("", PUERTO), Parada).serve_forever()
