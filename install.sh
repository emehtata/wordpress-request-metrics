#!/bin/sh
set -eu

namespace=${1:?usage: install.sh NAMESPACE VALUES_FILE}
values=${2:?usage: install.sh NAMESPACE VALUES_FILE}
test -f "$values" || { echo "Values file not found: $values" >&2; exit 1; }
values=$(cd "$(dirname "$values")" && pwd)/$(basename "$values")
cd "$(dirname "$0")"
secret=wordpress-request-metrics-tls
api=v1beta1.external.metrics.k8s.io
tmpdir=$(mktemp -d)
trap 'rm -f "$tmpdir/ca.key" "$tmpdir/ca.crt" "$tmpdir/ca.srl" "$tmpdir/tls.key" "$tmpdir/tls.crt" "$tmpdir/tls.csr" "$tmpdir/tls.ext" "$tmpdir/header-ca.crt" "$tmpdir/cert-pub" "$tmpdir/key-pub"; rmdir "$tmpdir"' EXIT
trap 'exit 1' HUP INT TERM
umask 077

helm template wordpress-request-metrics chart -n "$namespace" -f "$values" \
    --set-string apiService.caBundle=preflight --set-string requestHeader.caBundle=preflight >/dev/null

existing=$(kubectl get namespace "$namespace" --ignore-not-found -o name)
if [ -z "$existing" ]; then
    kubectl create namespace "$namespace"
fi

api_owner=$(kubectl get apiservice "$api" --ignore-not-found \
    -o 'jsonpath={.metadata.annotations.meta\.helm\.sh/release-name}')
api_namespace=$(kubectl get apiservice "$api" --ignore-not-found \
    -o 'jsonpath={.metadata.annotations.meta\.helm\.sh/release-namespace}')
existing_api=$(kubectl get apiservice "$api" --ignore-not-found -o name)
if [ -n "$existing_api" ] && { [ "$api_owner" != wordpress-request-metrics ] || [ "$api_namespace" != "$namespace" ]; }; then
    echo "Refusing to replace existing external metrics APIService owned by another release" >&2
    exit 1
fi

existing_secret=$(kubectl get secret "$secret" -n "$namespace" --ignore-not-found -o name)
if [ -n "$existing_secret" ]; then
    encoded=$(kubectl get secret "$secret" -n "$namespace" -o 'jsonpath={.data.tls\.crt}')
    printf '%s' "$encoded" | base64 -d > "$tmpdir/tls.crt"
    encoded=$(kubectl get secret "$secret" -n "$namespace" -o 'jsonpath={.data.tls\.key}')
    printf '%s' "$encoded" | base64 -d > "$tmpdir/tls.key"
    encoded=$(kubectl get secret "$secret" -n "$namespace" -o 'jsonpath={.data.ca\.crt}')
    printf '%s' "$encoded" | base64 -d > "$tmpdir/ca.crt"
    if [ ! -s "$tmpdir/ca.crt" ] && [ -n "$existing_api" ]; then
        encoded=$(kubectl get apiservice "$api" -o 'jsonpath={.spec.caBundle}')
        printf '%s' "$encoded" | base64 -d > "$tmpdir/ca.crt"
    fi
    if [ ! -s "$tmpdir/ca.crt" ]; then
        echo "Existing TLS secret has no CA and no matching APIService CA is available; refusing to replace it" >&2
        exit 1
    fi
else
    openssl req -x509 -newkey rsa:2048 -nodes -keyout "$tmpdir/ca.key" -out "$tmpdir/ca.crt" \
        -days 365 -subj '/CN=wordpress-request-metrics-ca' \
        -addext 'basicConstraints=critical,CA:TRUE' -addext 'keyUsage=critical,keyCertSign,cRLSign' >/dev/null 2>&1
    openssl req -new -newkey rsa:2048 -nodes -keyout "$tmpdir/tls.key" -out "$tmpdir/tls.csr" \
        -subj "/CN=wordpress-request-metrics.$namespace.svc" >/dev/null 2>&1
    printf '%s\n' "subjectAltName=DNS:wordpress-request-metrics.$namespace.svc" \
        'extendedKeyUsage=serverAuth' 'keyUsage=digitalSignature,keyEncipherment' > "$tmpdir/tls.ext"
    openssl x509 -req -in "$tmpdir/tls.csr" -CA "$tmpdir/ca.crt" -CAkey "$tmpdir/ca.key" -CAcreateserial \
        -out "$tmpdir/tls.crt" -days 365 -sha256 -extfile "$tmpdir/tls.ext" >/dev/null 2>&1
fi

openssl x509 -in "$tmpdir/tls.crt" -noout -checkend 0 >/dev/null
openssl verify -CAfile "$tmpdir/ca.crt" -purpose sslserver \
    -verify_hostname "wordpress-request-metrics.$namespace.svc" "$tmpdir/tls.crt" >/dev/null
openssl x509 -in "$tmpdir/tls.crt" -pubkey -noout > "$tmpdir/cert-pub"
openssl pkey -in "$tmpdir/tls.key" -pubout > "$tmpdir/key-pub"
cmp -s "$tmpdir/cert-pub" "$tmpdir/key-pub" || { echo "TLS certificate and key do not match" >&2; exit 1; }

if [ -z "$existing_secret" ]; then
    kubectl create secret generic "$secret" -n "$namespace" --type=kubernetes.io/tls \
        --from-file=tls.crt="$tmpdir/tls.crt" --from-file=tls.key="$tmpdir/tls.key" --from-file=ca.crt="$tmpdir/ca.crt"
else
    ca=$(base64 < "$tmpdir/ca.crt" | tr -d '\n')
    kubectl patch secret "$secret" -n "$namespace" --type merge -p "{\"data\":{\"ca.crt\":\"$ca\"}}"
fi

kubectl get configmap extension-apiserver-authentication -n kube-system \
    -o 'jsonpath={.data.requestheader-client-ca-file}' > "$tmpdir/header-ca.crt"
test -s "$tmpdir/header-ca.crt" || { echo "Kubernetes request-header CA is missing" >&2; exit 1; }
helm upgrade --install wordpress-request-metrics chart -n "$namespace" -f "$values" \
    --set-file apiService.caBundle="$tmpdir/ca.crt" --set-file requestHeader.caBundle="$tmpdir/header-ca.crt"
kubectl rollout status deployment/wordpress-request-metrics -n "$namespace" --timeout=300s
kubectl wait --for=condition=Available "apiservice/$api" --timeout=180s
