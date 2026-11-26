FROM python:3.13-alpine

WORKDIR /app
COPY request_counter.py external_metrics_api.py ./

USER 65532:65532
EXPOSE 9100 8443
