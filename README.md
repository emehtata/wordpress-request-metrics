# WordPress request metrics

A lightweight Apache request counter and shared Kubernetes external-metrics
adapter for request-driven WordPress HPAs. The sidecar samples Apache's
`Total Accesses` every two seconds and reports an approximate rolling
60-second count. The adapter sums the counts from ready, matching pods in each
allowed namespace and exposes `wordpress_requests_last_60s`.

This repository is standalone; it does not install WordPress or change existing
site releases. One adapter serves multiple namespaces. Kubernetes permits only
one APIService for `external.metrics.k8s.io/v1beta1`; this adapter cannot coexist
with another provider of that API.

## Requirements

- Kubernetes with API aggregation, HPA controller and a working `kubectl` context.
- Helm 3, OpenSSL, `make`, Python 3 for tests, and Docker to build/push.
- Permission to create the adapter namespace, APIService, namespaced Roles and
  RoleBindings, and workloads. Target namespaces must already exist.
- A registry reachable by the cluster and permission to push to it.
- WordPress pods using Apache with `mod_status`, `ExtendedStatus On` and
  `/server-status?auto` accessible from localhost only. Ensure WordPress rewrite
  rules do not intercept that path. Never expose server status publicly.

## Build and install

1. Choose an image repository and tag, then build and push:

   ```sh
   make build IMAGE=registry.example.com/wordpress-request-metrics TAG=0.1.2
   make push IMAGE=registry.example.com/wordpress-request-metrics TAG=0.1.2
   ```

2. Copy `examples/values.yaml` to `values.local.yaml` and edit the image,
   `targetNamespaces` and pod label selector. Use the same image/tag for the
   sidecars. Do not reuse a tag after changing image contents.

3. Install or update the shared adapter:

   ```sh
   make lint
   make install
   ```

   `NAMESPACE=wordpress-metrics` and `VALUES=values.local.yaml` are defaults;
   override either with `make install NAMESPACE=... VALUES=...`. Only the
   adapter namespace is created automatically. The installer refuses to take
   over an APIService owned by another Helm release or namespace. It generates
   a serving certificate, copies the cluster's public request-header CA, and
   waits for the deployment and APIService. Re-run it after changing values.
   The values file is passed directly to Helm; see `chart/values.yaml` for
   resource settings. `values.local.yaml` is ignored by Git.

4. Add `examples/sidecar.yaml` to each WordPress pod template and set its
   image. Configure Apache status; for Apache 2.4, enable `mod_status` and load
   an Apache server configuration such as:

   ```apache
   ExtendedStatus On
   <Location "/server-status">
       SetHandler server-status
       Require local
   </Location>
   ```

   Reload Apache using your image's deployment procedure. Confirm from the
   WordPress pod (use an HTTP client available in that image):

   ```sh
   kubectl exec -n SITE_NAMESPACE DEPLOYMENT_POD -c WORDPRESS_CONTAINER -- \
     curl -fsS 'http://127.0.0.1/server-status?auto'
   ```

   The output must contain `Total Accesses:`. WordPress `.htaccess` rules can
   intercept `/server-status`; one approach, if they use a `!-f` check, is
   mounting a ConfigMap key as a marker file at `/var/www/html/server-status`.
   Check the configuration of your image and WordPress deployment rather than
   exposing Apache status through your ingress.

5. Adapt `examples/hpa.yaml`: replace the namespace and target deployment,
   match the label selector to your values, choose an appropriate target, and
   apply it. Omit `spec.replicas` from the Deployment's Helm template while
   the HPA manages it, so upgrades do not reset the replica count. Verify:

   ```sh
   make verify SITE_NAMESPACE=site-one
   kubectl get hpa -n site-one
   kubectl describe hpa wordpress -n site-one
   ```

   The adapter needs at least one ready matching pod with a healthy sidecar.
   Verify each namespace separately. A pod-network policy must allow adapter
   connections to sidecar port 9100 and Kubernetes API access.

## Scaling and limitations

The example's `Value: 120` is a total count per 60 seconds, not requests per
second or a per-pod target. With one replica, Kubernetes' HPA tolerance (10%
by default) generally means more than 132 requests triggers two; with two
replicas, 60 or fewer permits scaling to one, subject to polling and behavior
policies. Tune for actual cache misses and available capacity. Counts are
approximate: sampling, pod restarts and HPA polling affect timing. Apache
internal requests, health checks and other non-sidecar requests may count;
the sidecar subtracts its own status scrape. It is not a measure of strictly
external traffic.

All matching ready pods in a namespace are aggregated. Use one independently
scaled workload per namespace with the configured label; this adapter does not
isolate multiple sites in one namespace. When the metric cannot be collected,
the adapter returns an error rather than zero. Restrict access to pod port
9100 using network policy: the sidecar HTTP endpoint is not authenticated.
RBAC limits the adapter to listing and getting pods in configured namespaces.

## Operations

`make test` runs isolated unit and installer tests; `make lint VALUES=...`
validates the chart. `make uninstall NAMESPACE=...` removes the adapter Helm
release and APIService, stopping metrics for all dependent HPAs. It leaves the
namespace and TLS Secret intact. It does not uninstall WordPress or its HPAs.

The generated serving certificate is valid for one year; its CA signing key is
not retained. Monitor expiry and schedule rotation before it expires. To
rotate, arrange a maintenance window, delete the `wordpress-request-metrics-tls`
Secret in the adapter namespace and re-run `make install` with the same
namespace and values. This creates a new CA and certificate and updates the
APIService; metric queries can fail during the transition. Verify the rollout,
APIService and both the metric and HPA afterwards. Preserve backups and access
to your cluster's recovery procedures.
