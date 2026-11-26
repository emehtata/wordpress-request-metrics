#!/bin/sh
set -eu

app=${1:?usage: verify-metric.sh NAMESPACE}
attempt=0
while [ "$attempt" -lt 12 ]; do
    if kubectl get --raw "/apis/external.metrics.k8s.io/v1beta1/namespaces/$app/wordpress_requests_last_60s"; then
        exit 0
    fi
    attempt=$((attempt + 1))
    sleep 5
done
echo "Request metric for $app is unavailable" >&2
exit 1
