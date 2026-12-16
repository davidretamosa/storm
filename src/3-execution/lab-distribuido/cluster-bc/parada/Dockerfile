# Stop service (the red button): parada.py + the Kubernetes client for Python.
# Build:  docker build -t lab-parada src/3-execution/lab-distribuido/cluster-bc/parada
FROM python:3.12-slim

RUN pip install --no-cache-dir "kubernetes>=31,<40"

WORKDIR /app
COPY parada.py .

# No root permissions: it only listens on 8080 and talks to the Kubernetes API
USER 10001
EXPOSE 8080
CMD ["python", "-u", "parada.py"]