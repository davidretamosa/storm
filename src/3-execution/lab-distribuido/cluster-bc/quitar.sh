#!/bin/sh
# Deletes cluster 1 of the distributed lab, volumes included: the InfluxDB data and the
# results stored in the cluster are lost (not the ones copied to resultados/).
# Usage, on pcb from lab-distribuido/cluster-bc:  ./quitar.sh
kubectl delete namespace lab-jmeter --ignore-not-found
