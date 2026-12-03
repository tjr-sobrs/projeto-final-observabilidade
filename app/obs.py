"""Instrumentacao dos tres pilares de observabilidade.

Este modulo concentra tudo o que e comum aos dois servicos:

- logs     : JSON em stdout, com trace_id e span_id injetados na linha
- metricas : contador e histograma no padrao RED, expostos em /metrics
- traces   : OpenTelemetry exportando por OTLP/HTTP para o Alloy

A ideia e que storefront.py e catalog.py so chamem `setup_observability(app)`
e nao precisem saber nada de OTel ou Prometheus.
"""

import json
import logging
import os
import sys
import time

from fastapi import FastAPI, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

SERVICE_NAME = os.getenv("OTEL_SERVICE_NAME", "app")

# ---------------------------------------------------------------- metricas ---
# Nomes e labels escolhidos para bater com o painel RED provisionado no Grafana.
# `route` usa o template da rota (/produtos/{produto_id}) e nao a URL concreta,
# para a cardinalidade nao explodir.
REQUESTS = Counter(
    "http_requests_total",
    "Total de requisicoes HTTP recebidas",
    ["method", "route", "status"],
)

LATENCY = Histogram(
    "http_request_duration_seconds",
    "Duracao das requisicoes HTTP em segundos",
    ["method", "route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)


# -------------------------------------------------------------------- logs ---
class JsonFormatter(logging.Formatter):
    """Formata cada linha como um JSON com o trace_id do contexto atual.

    O campo `trace_id` sai no formato `"trace_id":"<hex>"`, que e exatamente o
    que a regex do derivedFields do datasource Loki procura para transformar o
    valor em link para o Tempo.
    """

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "service": SERVICE_NAME,
            "logger": record.name,
            "message": record.getMessage(),
        }

        span = trace.get_current_span()
        ctx = span.get_span_context()
        if ctx.is_valid:
            payload["trace_id"] = format(ctx.trace_id, "032x")
            payload["span_id"] = format(ctx.span_id, "016x")

        extra = getattr(record, "extra_fields", None)
        if extra:
            payload.update(extra)

        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)

        # separators sem espaco: a saida fica `"trace_id":"abc"`, que e
        # exatamente o formato que a regex do derivedFields do Loki procura.
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _setup_logging() -> logging.Logger:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())

    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(os.getenv("LOG_LEVEL", "INFO").upper())

    # O uvicorn mantem handlers proprios; mandamos tudo para o root.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        logger.handlers = []
        logger.propagate = True

    return logging.getLogger(SERVICE_NAME)


log = _setup_logging()


# ------------------------------------------------------------------ traces ---
def _setup_tracing() -> None:
    resource = Resource.create(
        {
            "service.name": SERVICE_NAME,
            "service.namespace": "loja",
            "deployment.environment": os.getenv("ENVIRONMENT", "local"),
        }
    )

    provider = TracerProvider(resource=resource)
    endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://alloy:4318")
    provider.add_span_processor(
        BatchSpanProcessor(OTLPSpanExporter(endpoint=f"{endpoint}/v1/traces"))
    )
    trace.set_tracer_provider(provider)

    # Propaga o contexto do trace nas chamadas HTTP de saida (W3C traceparent),
    # que e o que faz um unico trace atravessar storefront -> catalog.
    HTTPXClientInstrumentor().instrument()


_setup_tracing()
tracer = trace.get_tracer(SERVICE_NAME)


# ------------------------------------------------------------------- setup ---
def setup_observability(app: FastAPI) -> None:
    """Liga metricas, logs de acesso e auto-instrumentacao no app."""

    @app.middleware("http")
    async def observe(request: Request, call_next):
        if request.url.path == "/metrics":
            return await call_next(request)

        started = time.perf_counter()
        try:
            response = await call_next(request)
            status = response.status_code
        except Exception:
            status = 500
            raise
        finally:
            elapsed = time.perf_counter() - started
            route = request.scope.get("route")
            route_label = getattr(route, "path", request.url.path)

            REQUESTS.labels(request.method, route_label, str(status)).inc()
            LATENCY.labels(request.method, route_label).observe(elapsed)

            log.info(
                "%s %s -> %s",
                request.method,
                request.url.path,
                status,
                extra={
                    "extra_fields": {
                        "http_method": request.method,
                        "http_route": route_label,
                        "http_status": status,
                        "duration_ms": round(elapsed * 1000, 2),
                    }
                },
            )

        return response

    @app.get("/metrics", include_in_schema=False)
    def metrics() -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.get("/health", include_in_schema=False)
    def health() -> dict:
        return {"status": "ok", "service": SERVICE_NAME}

    FastAPIInstrumentor.instrument_app(app, excluded_urls="/metrics,/health")
    log.info("observabilidade pronta para %s", SERVICE_NAME)
