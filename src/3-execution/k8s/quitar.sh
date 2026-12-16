#!/bin/sh
# Deletes the whole lab from the cluster, volumes included: the InfluxDB and Prometheus data
# and the results stored in the cluster are lost (not the ones copied to resultados/).
# Usage, from src/3-execution/k8s:  ./quitar.sh
kubectl delete namespace lab-jmeter --ignore-not-found
# Prometheus permissions are cluster-wide and are not deleted with the namespace
kubectl delete clusterrolebinding lab-jmeter-prometheus --ignore-not-found
kubectl delete clusterrole lab-jmeter-prometheus --ignore-not-found
