"""Optional providers are private to the observer writer."""
from __future__ import annotations

from importlib import import_module

from .contracts import TurnTrace
from .otlp_json import resource_attributes, span_attributes, trace_endpoint, validate_trace
from .settings import FutureAGISettings, is_allowed_endpoint


def detect_capabilities() -> dict[str, bool]:
    def available(module: str, attribute: str) -> bool:
        try:
            return hasattr(import_module(module), attribute)
        except Exception:
            return False

    sdk = available("opentelemetry.sdk.trace", "TracerProvider")
    http = sdk and available("opentelemetry.exporter.otlp.proto.http.trace_exporter", "OTLPSpanExporter")
    grpc = sdk and available("opentelemetry.exporter.otlp.proto.grpc.trace_exporter", "OTLPSpanExporter")
    return {"otel_http": http, "otel_grpc": grpc, "otel_sdk": http or grpc,
            "traceai": http and available("fi_instrumentation", "register")}


class _Ids:
    """Only the single writer can start spans on this provider."""
    trace_id = span_id = 0

    def generate_trace_id(self):
        return self.trace_id

    def generate_span_id(self):
        return self.span_id

    def is_trace_id_random(self):
        return True


def _transport(settings: FutureAGISettings, use_grpc: bool):
    headers = {"x-api-key": settings.api_key, "x-secret-key": settings.secret_key}
    if not all(v.strip() for v in headers.values()):
        raise ValueError("MISSING_CREDENTIALS")
    if use_grpc:
        import grpc
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter

        url = settings.grpc_url
        if not is_allowed_endpoint(url, has_credentials=True):
            raise ValueError("INVALID_ENDPOINT")
        return OTLPSpanExporter(endpoint=url, headers=headers, timeout=settings.timeout_sec,
                                insecure=url.lower().startswith("http://"),
                                compression=grpc.Compression.NoCompression)

    import requests
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

    class DirectSession(requests.Session):
        def send(self, request, **kwargs):
            kwargs["allow_redirects"] = False
            response = super().send(request, **kwargs)
            if 300 <= response.status_code < 400:
                raise ValueError("REDIRECT_DENIED")
            return response

    session = DirectSession()
    session.trust_env = False
    return OTLPSpanExporter(endpoint=trace_endpoint(settings.traces_url or settings.base_url),
                            headers=headers, timeout=settings.timeout_sec, session=session)


class Adapter:
    def __init__(self, settings: FutureAGISettings, mode: str):
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult

        resource = Resource(resource_attributes(settings.project_name))
        transport = _transport(settings, mode == "otel_grpc")

        class ReportingExporter(SpanExporter):
            confirmed = 0

            def export(self, spans):
                result = transport.export(spans)
                if result == SpanExportResult.SUCCESS:
                    self.confirmed += len(spans)
                return result

            def shutdown(self):
                transport.shutdown()

        self.ids = _Ids()
        self.exporter = ReportingExporter()
        self.timeout_ms = max(1, int(settings.timeout_sec * 1000))
        size = min(2048, max(32, settings.queue_max * 8))
        batch = min(size, max(1, settings.batch_size * 8))
        self.mask = None
        try:
            if mode == "traceai":
                from fi_instrumentation import TraceConfig, register
                from fi_instrumentation.fi_types import ProjectType

                self.mask = TraceConfig(
                    hide_inputs=True, hide_outputs=True, hide_input_messages=True,
                    hide_output_messages=True, hide_input_images=True, hide_input_text=True,
                    hide_output_text=True, hide_embedding_vectors=True, hide_error_details=True,
                )
                self.provider = register(
                    project_name=settings.project_name, project_type=ProjectType.OBSERVE,
                    batch=True, set_global_tracer_provider=False, verbose=False,
                    span_exporter=self.exporter, max_queue_size=size, max_export_batch_size=batch,
                )
                self.provider.id_generator = self.ids
            else:
                self.provider = TracerProvider(resource=resource, id_generator=self.ids,
                                               shutdown_on_exit=False)
                self.provider.add_span_processor(BatchSpanProcessor(
                    self.exporter, max_queue_size=size, max_export_batch_size=batch,
                    schedule_delay_millis=1000, export_timeout_millis=self.timeout_ms,
                ))
            self.tracer = self.provider.get_tracer("huigou.observe")
        except Exception:
            transport.shutdown()
            raise

    def send(self, turns: list[TurnTrace]) -> str | None:
        from opentelemetry import trace
        from opentelemetry.context import Context

        expected = self.exporter.confirmed
        for turn in turns:
            validate_trace(turn)
            contexts = {None: Context()}
            active = []
            self.ids.trace_id = int(turn.trace_id, 16)
            try:
                for record in turn.spans:
                    self.ids.span_id = int(record.span_id, 16)
                    parent_ctx = contexts[record.parent_span_id]
                    attrs = span_attributes(record)
                    if self.mask:
                        attrs = {k: self.mask.mask(k, v) for k, v in attrs.items()}
                    kind = trace.SpanKind.SERVER if not record.parent_span_id else (
                        trace.SpanKind.CLIENT if record.kind == "LLM" else trace.SpanKind.INTERNAL)
                    span = self.tracer.start_span(
                        record.name, context=parent_ctx, start_time=record.start_ns,
                        attributes=attrs, kind=kind, record_exception=False, set_status_on_exception=False,
                    )
                    active.append((span, record.end_ns))
                    contexts[record.span_id] = trace.set_span_in_context(span, parent_ctx)
                    span.set_status(trace.StatusCode.ERROR if record.outcome in ("error", "cancelled")
                                    else trace.StatusCode.OK)
                    expected += 1
            finally:
                for span, end in reversed(active):
                    span.end(end_time=end)
        if not self.provider.force_flush(timeout_millis=self.timeout_ms) or self.exporter.confirmed != expected:
            return "SDK_EXPORT_ERROR"
        return None

    def close(self):
        self.provider.shutdown()
