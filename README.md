# Synthetic Traffic Generation Engine

PAE project in collaboration with ITNow.

## Repository Structure
* `src/1-input/`: Reference Java application (.jar) and synthetic log generator.
* `src/2-processing/`: Python orchestration engine (parsing of the .jar and logs, and generation of the .jmx).
* `src/3-execution/`: Infrastructure configuration (Dockerfiles and Kubernetes manifests).

## Requirements
* Python 3.10+
* JDK 17+ / Maven
* Docker and Kubernetes (Minikube / Kind)
