"""Optional OpenTelemetry tracing of agent runs (Arize Phoenix, ../phoenix).

No-op unless OTEL_EXPORTER_OTLP_TRACES_ENDPOINT is set — the full OTLP/HTTP
traces URL, e.g. http://host.docker.internal:6006/v1/traces. PHOENIX_API_KEY
(a Phoenix system key; start.sh copies it from ../phoenix/.env) is sent as
the bearer token, since Phoenix runs with auth on: traces carry full prompts
and tool output, private data included.

The legacy OTEL_EXPORTER_OTLP_ENDPOINT is still honoured as a base URL
(/v1/traces is appended unless already present — the old .env.example put
the full path there, which the exporter would have doubled).

Each background job is one trace: job_trace() opens a root span, tags it
with the job's session (engagement session for devteam/hardware/debate, so
every phase groups together) and metadata, and every agent run, LLM call and
tool call inside the job nests under it.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Iterator

PROJECT_NAME = "smolagents"

_tracer = None  # set by setup_telemetry() when tracing is on


def _traces_endpoint() -> str:
    url = os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "").strip()
    if url:
        return url
    base = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip().rstrip("/")
    if not base:
        return ""
    return base if base.endswith("/v1/traces") else f"{base}/v1/traces"


def setup_telemetry() -> bool:
    """Instrument smolagents if an endpoint is configured. Returns whether
    tracing is on."""
    global _tracer
    endpoint = _traces_endpoint()
    if not endpoint:
        return False

    from openinference.instrumentation.smolagents import SmolagentsInstrumentor
    from openinference.semconv.resource import ResourceAttributes
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    headers = {}
    key = os.environ.get("PHOENIX_API_KEY", "").strip()
    if key:
        headers["authorization"] = f"Bearer {key}"
    else:
        print("[telemetry] PHOENIX_API_KEY unset — Phoenix (auth on) will "
              "reject traces with 401; run phoenix/start.sh then smolagents/start.sh")

    provider = TracerProvider(resource=Resource.create({
        ResourceAttributes.PROJECT_NAME: PROJECT_NAME,
        "service.name": "smolagents",
    }))
    provider.add_span_processor(
        BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint, headers=headers)))
    SmolagentsInstrumentor().instrument(tracer_provider=provider)
    _tracer = provider.get_tracer("makerops.smolagents.jobs")
    print(f"[telemetry] tracing agent runs to {endpoint} (project {PROJECT_NAME})")
    return True


@contextlib.contextmanager
def job_trace(job: dict, session_id: str) -> Iterator[None]:
    """Root span for one background job. No-op when tracing is off; never
    lets a tracing failure break the job."""
    if _tracer is None:
        yield
        return
    from openinference.instrumentation import using_metadata, using_session
    from openinference.semconv.trace import OpenInferenceSpanKindValues, SpanAttributes

    kind = next((k for k in ("devteam", "hardware", "debate", "liaison")
                 if job.get(k)), "job")
    brief = job.get("brief") if isinstance(job.get("brief"), dict) else {}
    attrs = {
        SpanAttributes.OPENINFERENCE_SPAN_KIND: OpenInferenceSpanKindValues.CHAIN.value,
        SpanAttributes.SESSION_ID: session_id,
        "makerops.job.id": str(job.get("id", "")),
        "makerops.job.kind": kind,
    }
    objective = brief.get("objective")
    if isinstance(objective, str):
        attrs[SpanAttributes.INPUT_VALUE] = objective
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(using_session(session_id))
            stack.enter_context(using_metadata(
                {"job_id": str(job.get("id", "")), "kind": kind}))
            stack.enter_context(
                _tracer.start_as_current_span(f"job {kind}", attributes=attrs))
        except Exception as exc:  # noqa: BLE001 — tracing must never break a job
            print(f"[telemetry] could not open job trace: {exc!r}")
        yield


def annotate_current_span(attributes: dict) -> None:
    """Set attributes on the active span (the job root span inside
    job_trace). No-op when tracing is off."""
    if _tracer is None:
        return
    try:
        from opentelemetry import trace

        span = trace.get_current_span()
        for key, value in attributes.items():
            span.set_attribute(key, value)
    except Exception as exc:  # noqa: BLE001 — tracing must never break a job
        print(f"[telemetry] could not annotate span: {exc!r}")
