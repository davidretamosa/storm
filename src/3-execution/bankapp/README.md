# Bankapp: the project's example app

STORM works with any application: in the Kubernetes lab (`../k8s`) the app under test is the
**target app** (`objetivo`), which is deployed with `../k8s/desplegar-objetivo.sh` from its image or
its `.jar`. The bankapp (`src/1-input/java-app-mock`) is the example app the team built to test it
end to end.

| File | What it is |
|---|---|
| `construir-imagen.sh` | Builds the bankapp from a Git branch and creates the `bankapp` image on this machine |
| `Dockerfile` | Maven build inside Docker (no Java needed on the machine) |

## Usage

With the image published by GitHub Actions (nothing to build):

```bash
../k8s/desplegar-objetivo.sh --imagen ghcr.io/davidretamosa/storm-bankapp --salud /actuator/health/readiness
```

Or building it on the machine (for example, to test the code of another branch):

```bash
./construir-imagen.sh                           # code from origin/develop (default)
./construir-imagen.sh origin/feature/java-app   # or from another branch
../k8s/desplegar-objetivo.sh --imagen bankapp:latest --salud /actuator/health/readiness
```

`--salud` (health) uses the Spring Boot endpoint that says when the app is ready. Every time it is
deployed, the bankapp starts with the initial data from its `data.sql` (users and accounts 1 to 3).
