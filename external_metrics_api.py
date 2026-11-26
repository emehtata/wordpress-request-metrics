#!/usr/bin/env python3
import http.server
import json
import os
import ssl
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

API_SERVER = "https://kubernetes.default.svc"
TOKEN_PATH = "/var/run/secrets/kubernetes.io/serviceaccount/token"
API_CA_PATH = "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt"
REQUESTHEADER_CA_PATH = "/var/run/requestheader/requestheader-client-ca-file"
METRIC_NAME = "wordpress_requests_last_60s"
POD_LABEL_KEY = os.environ.get("POD_LABEL_KEY", "app")
POD_LABEL_VALUE = os.environ.get("POD_LABEL_VALUE", "wordpress")
METRIC_LABELS = {POD_LABEL_KEY: POD_LABEL_VALUE}
POD_SELECTOR = f"{POD_LABEL_KEY}={POD_LABEL_VALUE}"
ALLOWED_NAMESPACES = {name.strip() for name in os.environ.get("ALLOWED_NAMESPACES", "").split(",") if name.strip()}


def get_json(url, token=None, timeout=5):
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(
        request, timeout=timeout, context=ssl.create_default_context(cafile=API_CA_PATH)
    ) as response:
        return json.load(response)


def request_count(namespace):
    with open(TOKEN_PATH, encoding="utf-8") as token_file:
        token = token_file.read().strip()
    selector = urllib.parse.urlencode({"labelSelector": POD_SELECTOR})
    pods_url = (
        f"{API_SERVER}/api/v1/namespaces/{urllib.parse.quote(namespace)}/pods?{selector}"
    )
    pods = get_json(pods_url, token)
    total = 0
    ready_pods = 0

    for pod in pods.get("items", []):
        status = pod.get("status", {})
        conditions = status.get("conditions", [])
        if (
            status.get("phase") != "Running"
            or not status.get("podIP")
            or pod.get("metadata", {}).get("deletionTimestamp")
            or not any(c.get("type") == "Ready" and c.get("status") == "True" for c in conditions)
        ):
            continue

        metric_url = f"http://{status['podIP']}:9100/requests"
        metric = get_json(metric_url, timeout=5)
        value = metric.get("requests")
        if not isinstance(value, int) or value < 0:
            raise ValueError(f"invalid request metric from pod {pod['metadata']['name']}")
        total += value
        ready_pods += 1

    if ready_pods == 0:
        raise RuntimeError(f"no ready WordPress pods in namespace {namespace}")
    return total


class Handler(http.server.BaseHTTPRequestHandler):
    def _send_json(self, status, body):
        payload = json.dumps(body, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _send_status(self, status, reason, message):
        self._send_json(
            status,
            {
                "apiVersion": "v1",
                "kind": "Status",
                "status": "Failure",
                "reason": reason,
                "message": message,
                "code": status,
            },
        )

    def do_GET(self):
        if not self.connection.getpeercert():
            self._send_status(401, "Unauthorized", "aggregated API client certificate required")
            return
        if not self.headers.get("X-Remote-User"):
            self._send_status(401, "Unauthorized", "authenticated user header required")
            return

        path = urllib.parse.urlsplit(self.path).path
        if path == "/apis/external.metrics.k8s.io/v1beta1":
            self._send_json(
                200,
                {
                    "apiVersion": "v1",
                    "kind": "APIResourceList",
                    "groupVersion": "external.metrics.k8s.io/v1beta1",
                    "resources": [
                        {
                            "name": "*",
                            "singularName": "",
                            "namespaced": True,
                            "kind": "ExternalMetricValueList",
                            "verbs": ["get"],
                        }
                    ],
                },
            )
            return

        parts = path.strip("/").split("/")
        if (
            len(parts) != 6
            or parts[:4] != ["apis", "external.metrics.k8s.io", "v1beta1", "namespaces"]
            or parts[5] != METRIC_NAME
        ):
            self._send_status(404, "NotFound", "external metric not found")
            return

        namespace = parts[4]
        if namespace not in ALLOWED_NAMESPACES:
            self._send_status(404, "NotFound", "namespace not found")
            return

        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        selector = query.get("labelSelector", [""])[0]
        if selector not in ("", POD_SELECTOR):
            self._send_json(
                200,
                {
                    "apiVersion": "external.metrics.k8s.io/v1beta1",
                    "kind": "ExternalMetricValueList",
                    "metadata": {},
                    "items": [],
                },
            )
            return

        try:
            value = request_count(namespace)
        except (OSError, ValueError, RuntimeError, urllib.error.URLError) as error:
            print(f"metric collection failed for {namespace}: {error}", flush=True)
            self._send_status(503, "ServiceUnavailable", "request metric temporarily unavailable")
            return

        self._send_json(
            200,
            {
                "apiVersion": "external.metrics.k8s.io/v1beta1",
                "kind": "ExternalMetricValueList",
                "metadata": {},
                "items": [
                    {
                        "metricName": METRIC_NAME,
                        "metricLabels": METRIC_LABELS,
                        "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                        "window": 60,
                        "value": str(value),
                    }
                ],
            },
        )

    def log_message(self, _format, *_args):
        return


if __name__ == "__main__":
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(
        os.environ.get("TLS_CERT", "/tls/tls.crt"),
        os.environ.get("TLS_KEY", "/tls/tls.key"),
    )
    context.load_verify_locations(
        os.environ.get("REQUESTHEADER_CA", REQUESTHEADER_CA_PATH)
    )
    context.verify_mode = ssl.CERT_REQUIRED
    server = http.server.ThreadingHTTPServer(("0.0.0.0", 8443), Handler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.serve_forever()
