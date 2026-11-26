NAMESPACE ?= wordpress-metrics
VALUES ?= values.local.yaml
IMAGE ?=
TAG ?= 0.1.2
SITE_NAMESPACE ?=

.PHONY: install build push test lint verify uninstall

install:
	sh ./install.sh "$(NAMESPACE)" "$(VALUES)"

build:
	@test -n "$(IMAGE)" || { echo "Set IMAGE to your image repository" >&2; exit 1; }
	docker build -t "$(IMAGE):$(TAG)" .

push:
	@test -n "$(IMAGE)" || { echo "Set IMAGE to your image repository" >&2; exit 1; }
	docker push "$(IMAGE):$(TAG)"

test:
	PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -p 'test_*.py' -v

lint:
	helm lint chart -f "$(VALUES)" --set-string apiService.caBundle=preflight --set-string requestHeader.caBundle=preflight

verify:
	@test -n "$(SITE_NAMESPACE)" || { echo "Set SITE_NAMESPACE to a monitored namespace" >&2; exit 1; }
	sh ./verify-metric.sh "$(SITE_NAMESPACE)"

uninstall:
	helm uninstall wordpress-request-metrics -n "$(NAMESPACE)"
