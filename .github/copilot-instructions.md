# Project instructions

- Keep the adapter and counter lightweight and use Python's standard library.
- Do not add site names, registry addresses, or cluster-specific configuration to code or chart defaults. Use chart values and environment variables.
- Preserve the shared namespace allowlist, namespaced least-privilege RBAC, TLS verification, and APIService ownership safeguards.
- Keep the sidecar, external metric name, HPA examples, installer, and documentation consistent.
- Add focused tests for behavior changes; run `make test` and `make lint VALUES=examples/values.yaml`.
- Do not deploy, publish images, modify a cluster, or commit without an explicit request.
