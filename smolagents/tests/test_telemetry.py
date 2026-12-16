"""Tracing wiring: endpoint resolution and the per-job root span."""

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agents import telemetry


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for var in ("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "OTEL_EXPORTER_OTLP_ENDPOINT",
                "PHOENIX_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(telemetry, "_tracer", None)


def test_off_without_endpoint():
    assert telemetry._traces_endpoint() == ""
    assert telemetry.setup_telemetry() is False


def test_traces_endpoint_used_as_is(monkeypatch):
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "http://p:6006/v1/traces")
    assert telemetry._traces_endpoint() == "http://p:6006/v1/traces"


@pytest.mark.parametrize("base", ["http://p:6006", "http://p:6006/", "http://p:6006/v1/traces"])
def test_legacy_base_endpoint_not_doubled(monkeypatch, base):
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", base)
    assert telemetry._traces_endpoint() == "http://p:6006/v1/traces"


def test_job_trace_noop_when_off():
    with telemetry.job_trace({"id": "j1"}, "job:j1"):
        pass  # no tracer, no error


def _memory_tracer(monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(telemetry, "_tracer", provider.get_tracer("test"))
    return exporter


def test_job_trace_root_span(monkeypatch):
    exporter = _memory_tracer(monkeypatch)
    job = {"id": "j2", "devteam": {"session_id": "s9"},
           "brief": {"objective": "build the thing"}}
    with telemetry.job_trace(job, "devteam:s9"):
        pass
    (span,) = exporter.get_finished_spans()
    assert span.name == "job devteam"
    assert span.attributes["session.id"] == "devteam:s9"
    assert span.attributes["makerops.job.id"] == "j2"
    assert span.attributes["input.value"] == "build the thing"
    assert span.attributes["openinference.span.kind"] == "CHAIN"


def test_job_failure_recorded_and_propagated(monkeypatch):
    exporter = _memory_tracer(monkeypatch)
    with pytest.raises(RuntimeError), telemetry.job_trace({"id": "j3"}, "job:j3"):
        raise RuntimeError("boom")
    (span,) = exporter.get_finished_spans()
    assert span.status.status_code.name == "ERROR"
