#!/bin/sh
# Deletes what is on PC A (bankapp and Prometheus), Prometheus volume included.
# Usage, on PC A from lab-distribuido/pc-a:  ./quitar.sh
kubectl delete namespace lab-jmeter --ignore-not-found
# Prometheus permissions are cluster-wide and are not deleted with the namespace
kubectl delete clusterrolebinding lab-jmeter-prometheus --ignore-not-found
kubectl delete clusterrole lab-jmeter-prometheus --ignore-not-found
