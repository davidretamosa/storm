# Load lab with Docker Compose

The simplest version of the lab: everything runs on your own computer with Docker Compose.
JMeter sends requests to a test app, InfluxDB stores the results, Prometheus and
cAdvisor measure CPU and memory, and Grafana shows it all.

```
JMeter ──HTTP requests──▶ app
  └──test metrics──▶ InfluxDB ──┐
cAdvisor ──▶ Prometheus ────────┴──▶ Grafana
```

It is also the **base of the Kubernetes lab** (`../k8s`): it reuses the app,
the JMeter image, the `plan.jmx` and the Grafana configuration from here.

## Requirements

Docker Desktop open and running.

## Usage

From this folder (`src/3-execution/lab-jmeter`):

```bash
docker compose up -d --build          # starts the app, InfluxDB, Prometheus, cAdvisor and Grafana
docker compose run --rm jmeter        # runs the test (20 users, 100 loops each)
docker compose stop                   # stops it without deleting anything (docker compose start to resume)
```

| Service    | URL |
|------------|-----|
| App        | http://localhost:8080/hello |
| Grafana    | http://localhost:3000/d/lab-jmeter/lab-jmeter (admin / admin) |
| Prometheus | http://localhost:9090 |
| cAdvisor   | http://localhost:8081 |

The results of the last test are kept in `resultados/resultados.jtl` (overwritten on
every test).

### Changing the load

`plan.jmx` accepts the same properties as the Kubernetes lab. For example,
80 users for 2 minutes:

```bash
docker compose run --rm jmeter -n -t /test/plan.jmx -l /resultados/resultados.jtl -f -Jvusers=80 -Jrampup=10 -Jduration=120 -Jloops=-1
```

| Property | What it is | Default |
|---|---|---|
| `vusers` | concurrent users | 20 |
| `rampup` | seconds to reach all users | 30 |
| `duration` | maximum duration in seconds | 86400 (no practical limit) |
| `loops` | loops per user (`-1` = unlimited, until `duration`) | 100 |
| `host`, `port` | target app | `app`, `8080` |

## What is in each folder

| Folder / file | What it is |
|---|---|
| `app/` | Test app: `App.java` with two endpoints (`/hello` answers immediately, `/slow` takes 300 ms) and its `app.jar` |
| `jmeter/` | JMeter 5.6.3 image and the `plan.jmx` test plan |
| `prometheus/` | Prometheus configuration (reads cAdvisor) |
| `grafana/provisioning/` | Datasources and the "Lab JMeter" dashboard, loaded when Grafana starts |
| `docker-compose.yml` | All the services; JMeter only starts with `docker compose run` |

## Known limitations

- **CPU and memory of Docker as a whole, not per container**: with Docker Desktop, cAdvisor
  v0.49.1 cannot tell containers apart. The Kubernetes lab does give per-pod data.
- **Port 8081 (cAdvisor)**: if another program uses it, cAdvisor does not start. You can change it only
  on your machine with a `docker-compose.override.yml` next to `docker-compose.yml` (do not commit it):
  `services: { cadvisor: { ports: !override ["8088:8080"] } }`.
- **No verdict or test history**: for pass criteria, scenarios and results
  saved per test, use the Kubernetes lab (`../k8s`).
- **Default passwords** (Grafana admin/admin, InfluxDB without a password): local use only.
