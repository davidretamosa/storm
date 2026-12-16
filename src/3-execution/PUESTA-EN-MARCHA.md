# Getting started: STORM end to end

Guide for any group to set up **the three parts together on their own PC** and run a full
load test: build the bankapp, get its `.jar` and its logs, generate the `.jmx` plan
with the AI model and run it in the lab, with a verdict and charts in Grafana.

```
 1-input                       2-processing                     3-execution
 ───────                       ────────────                     ───────────
 bankapp (code) ──▶ image ──▶ .jar ──┐
                                     ├──▶ main.py ──▶ plan.jmx ──▶ JMeter ──▶ bankapp
 logs/bankapp.jsonl ─────────────────┘   (AI model)                 │
                                                                     └──▶ InfluxDB / Prometheus
                                                                          ──▶ Grafana + verdict
```

Everything runs locally, on Docker Desktop's Kubernetes. Approximate time the first time:
20-30 minutes (mostly downloads). After that, 5 minutes.

The guide uses the **bankapp**, the project's example app, but the lab works with
any application: the end explains [how to test another app](#with-another-application).

---

## 0. Requirements (only once)

| What | What for | How to check it |
|---|---|---|
| **Docker Desktop** with **Kubernetes enabled** (*Settings → Kubernetes → Enable Kubernetes*) | Build the bankapp and set up the lab | `kubectl get nodes` shows `docker-desktop   Ready` |
| **Git for Windows** (includes **Git Bash**) | Clone the repository and run the `.sh` scripts | `git --version` |
| **Python 3.11 or later** from [python.org](https://www.python.org/downloads/) (includes the `py` launcher) | Generate the plan with the AI model | `py -3 --version` |

There is no need to install Java, Maven or JMeter: all of that runs inside Docker.

> **All the commands in this guide are typed in Git Bash**, unless stated otherwise.
> Docker Desktop must be running (green whale icon).

## 1. Clone the repository

```bash
git clone -b develop https://github.com/davidretamosa/storm.git
cd storm
```

From here on, all paths are relative to this `storm` folder.

## 2. Build the bankapp (1-input)

```bash
src/3-execution/bankapp/construir-imagen.sh
```

It builds the code in `src/1-input/java-app-mock` (branch `origin/develop`) inside Docker and creates
the `bankapp` image. The first time it takes a few minutes because Maven downloads the dependencies.
To build another branch: `src/3-execution/bankapp/construir-imagen.sh origin/feature/java-app`.

When it finishes it should print `bankapp image ready`.

## 3. Get the bankapp's `.jar`

The AI generator reads the `.jar` to know which endpoints and which JSON bodies exist. We take it
from the image we have just built:

```bash
mkdir -p entrada
docker create --name bankapp-jar bankapp:latest
MSYS_NO_PATHCONV=1 docker cp bankapp-jar:/app/app.jar entrada/bankapp.jar
docker rm bankapp-jar
```

It ends up in `entrada/bankapp.jar` (about 55 MB). The `entrada/` (input) folder is only a work folder and Git
ignores it.

## 4. Choose the logs

From the logs the generator learns **how people use the app** (what they do after what, how long
they take between requests, which amounts...). There are two options:

**A. The repository's reference logs (recommended to start).** They are already in
`src/1-input/java-app-mock/logs/bankapp.jsonl`: 548 requests from 107 sessions written by the
real bankapp. Nothing to do.

**B. Your own logs from the running bankapp.** The bankapp writes every request to
`/app/logs/bankapp.jsonl`. If you have used it (with Postman, curl, a front end...) after
step 5, you can copy them like this:

```bash
MSYS_NO_PATHCONV=1 kubectl -n lab-jmeter exec deploy/objetivo -- cat /app/logs/bankapp.jsonl > entrada/bankapp.jsonl
```

Careful: the file is emptied every time the bankapp restarts, and it also includes the requests
of the load tests you have run.

## 5. Start the lab (3-execution)

First the lab, and then the app to be tested (the **target app**, `objetivo`):

```bash
src/3-execution/k8s/desplegar.sh
src/3-execution/k8s/desplegar-objetivo.sh --imagen bankapp:latest --salud /actuator/health/readiness
```

`desplegar.sh` starts JMeter, InfluxDB, Prometheus and Grafana on Kubernetes; the first time
it also builds the JMeter image (1-2 minutes). `desplegar-objetivo.sh` deploys the
bankapp you built in step 2 (`--salud` is the path that says when it is ready; without
it, it is enough for its port to respond). It ends with:

```
Target app ready: bankapp:latest, port 8080 (from the machine: http://localhost:30081)
```

If you do not want to build the bankapp (steps 2 and 3), you can use the image published by GitHub:
`--imagen ghcr.io/davidretamosa/storm-bankapp`.

Before continuing, check that all the pods are `1/1 Running` (the bankapp takes about
20 seconds to start):

```bash
kubectl -n lab-jmeter get pods
```

## 6. Generate the `.jmx` plan (2-processing)

The first time, set up the Python environment:

```bash
cd src/2-processing
py -3 -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt
cd ../..
```

> Use `py -3`, not `python`: Git Bash's `python` (MSYS2) creates the environment in `.venv/bin` and
> the commands in this guide would not find it.

Generate the plan with the `.jar` and the logs:

```bash
cd src/2-processing
PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe main.py \
  --jar ../../entrada/bankapp.jar \
  --logs ../1-input/java-app-mock/logs/bankapp.jsonl \
  --session \
  --output ../../entrada/plan.jmx
cd ../..
```

- `--session` is required with the bankapp: each virtual user logs in
  (`POST /api/sessions`) and sends the `X-Session-Id` header in every request.
- If you chose option B in step 4, change `--logs` to `../../entrada/bankapp.jsonl`.
- There is no need for `--host` or `--port`: the lab tells the plan where the bankapp is.

It should end with `Plan generated: ../../entrada/plan.jmx`. The other generator options
are in [`src/2-processing/README.md`](../2-processing/README.md).

## 7. Load the plan and run the test

```bash
src/3-execution/k8s/cargar-plan.sh entrada/plan.jmx
src/3-execution/k8s/lanzar-prueba.sh humo storm
```

`humo` (smoke) is a short test to check that everything works: with only 2 users it may finish
in a few seconds and with 20-30 requests, and that is normal. If it goes well, run a real one:

| Scenario | Users | Duration | Question it answers |
|---|---|---|---|
| `humo` (smoke)   | 2   | 30 s  | Does everything work? |
| `normal` | 20  | 3 min | Does it handle day-to-day load comfortably? |
| `pico` (peak)   | 80 at once | 2 min | What do users notice with 4 times more traffic? |
| `estres` (stress) | up to 150 | 5 min | Where does it start to struggle? |
| `rotura` (breaking point) | up to 400, without pauses | 10 min | Where is the app's limit? |

```bash
src/3-execution/k8s/lanzar-prueba.sh normal storm
```

The generator's plans reproduce the **real pauses** of users between requests, so
they generate little traffic: with 20 users, `normal` gives around 1 request per second.
To really push the app, use `rotura`, which removes the pauses.

The plan is loaded once and can be run with as many scenarios as you want. You only need to
load it again (`cargar-plan.sh`) when you generate a new one.

**Splitting the load across several JMeters.** Adding `--workers N`, Kubernetes starts N
JMeter workers, the test is split across them and they shut down by themselves when it finishes. The scenario
users are the total, so the result is comparable with the test without workers:

```bash
src/3-execution/k8s/lanzar-prueba.sh normal storm --workers 3
```

It is useful when a single JMeter cannot generate all the load. The details are in
[k8s/README.md](k8s/README.md#distributed-tests---workers-n).

## 8. See the results

**In the terminal**, when each test finishes, a table per operation and the verdict are shown:

```
=== TEST RESULTS ===
Operation                                  Requests    Server errors   4xx rejects    Average
Log in                                          62            0.00%         0.00%       10 ms
POST /api/accounts/{id}/withdraw                 10            0.00%       100.00%       11 ms
GET /api/accounts/{id}                           82            0.00%         0.00%        8 ms
...
TOTAL                                           197            0.00%         8.63%

=== PASS CRITERIA ===
[OK]    Server errors: no operation is above 0.1 % (worst: 0.00 %)
[OK]    Latency: 95 % of requests respond in 22 ms or less (maximum 500 ms)

VERDICT: TEST PASSED
Results saved in k8s/resultados/normal-storm-20261029-123248 (report: informe/index.html)
```

- **Server errors** (5xx or no response): the app has failed. They count for the verdict.
- **4xx rejections**: the app has correctly rejected a wrong request (for example, insufficient
  balance). They are informative and do not fail the test.
- The test **fails** if any operation exceeds 0.1 % server errors or if
  95 % of the requests do not respond in less than 500 ms.

**In the browser**:

| What | Where |
|---|---|
| Live charts (requests/s, times, errors, CPU and memory) | http://localhost:30000/d/lab-jmeter-k8s (admin / admin) |
| Full HTML report of each test | `src/3-execution/k8s/resultados/<test>/informe/index.html` |

The charts show the last 15 minutes; if the test was earlier, change the time range
at the top right.

## 9. Shut down

```bash
src/3-execution/k8s/quitar.sh
```

It removes the lab from the cluster. To start again another day, just repeat steps 5
and 7; steps 1-4 and 6 are only repeated if the bankapp code changes or you want another plan.

---

## With another application

The lab does not depend on the bankapp: the app under test is given when deploying it and inside
the cluster it is always called `objetivo` (target). All 3-execution needs is the app and the plan:

```bash
# The app comes as an image (in any language), from a registry or built on the machine:
src/3-execution/k8s/desplegar-objetivo.sh --imagen registry.company.com/their-app:1.0 --puerto 9000

# Or it comes as an executable .jar (the same one 2-processing receives):
src/3-execution/k8s/desplegar-objetivo.sh --jar entrada/their-app.jar --puerto 8080 [--java 17]

# And then, just like with the bankapp:
src/3-execution/k8s/cargar-plan.sh entrada/plan.jmx
src/3-execution/k8s/lanzar-prueba.sh humo storm
```

- `--puerto` (port): where the app listens (default 8080). The plan receives it as `${__P(port)}` and
  the app name as `${__P(host)}`, so there is no need to touch the `.jmx`.
- `--salud /path` (health): optional, a path that answers 200 when the app is ready. Without it,
  it is enough for the port to accept connections.
- The pass criteria are in `k8s/criterios/objetivo.properties` (by default, the
  bankapp's: 0.1 % server errors and a 500 ms p95); adjust them to what is required of
  the app.

The plan does have to be made for that app: 2-processing generates it from its `.jar` and
its logs, which must be in a format 2-processing can read.

---

## Common problems

| Symptom | Cause and solution |
|---|---|
| `kubectl: command not found` or `connection refused` | Kubernetes is not enabled or Docker Desktop is not running. Enable it in *Settings → Kubernetes* and wait until the icon is green. |
| `.venv/Scripts/python.exe: No such file or directory` | The environment was created with Git Bash's `python`. Delete `src/2-processing/.venv` and repeat step 6 with `py -3`. |
| `UnicodeEncodeError` when generating the plan | `PYTHONIOENCODING=utf-8` is missing in front of the command. |
| The test gives many 500 or "no response" errors right at the start | The bankapp had not started yet. Check that it is `1/1` with `kubectl -n lab-jmeter get pods` and repeat. |
| When starting Docker, the bankapp already has load or Grafana shows a test you did not run | A test that was left half-way (for example, when the PC was shut down) starts again by itself. Stop it with `kubectl -n lab-jmeter delete job jmeter` and restart the app with `kubectl -n lab-jmeter rollout restart deploy/objetivo`. |
| `desplegar-objetivo.sh` says the app never became ready | The image cannot be downloaded, the app does not start or it listens on another port. The message itself says what to check (`describe pod` and `logs`). If the app takes long to start or has no health path, remove `--salud`. |
| Grafana is empty | Check the time range (by default, the last 15 minutes). |
| Many "4xx rejections" in withdrawals and transfers | It is normal with the current model: the generator picks random amounts and many exceed the balance. The app responds correctly; it is not a failure. |

More detail on each part: [`k8s/README.md`](k8s/README.md) (lab, scenarios,
criteria), [`bankapp/README.md`](bankapp/README.md) and
[`src/2-processing/README.md`](../2-processing/README.md) (generator).
