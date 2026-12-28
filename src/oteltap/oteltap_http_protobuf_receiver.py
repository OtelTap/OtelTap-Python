from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable

from opentelemetry.proto.logs.v1.logs_pb2 import LogRecord, ResourceLogs
from opentelemetry.proto.metrics.v1.metrics_pb2 import Metric, ResourceMetrics
from opentelemetry.proto.trace.v1.trace_pb2 import ResourceSpans, Span

from ._message_channel import G, T, Predicate, _MessageChannel
from .exceptions import OtelTapInitializationError, OtelTapPollingError
from .oteltap_core import OtelTapCore, OtelTapFlags, OtelTapStatus
from .oteltap_http_protobuf_receiver_settings import OtelTapHttpProtobufReceiverSettings

_POLL_INTERVAL_MS = 256


class OtelTapHttpProtobufReceiver:
    """Receives, streams, and optionally prints or forwards OTLP/HTTP protobuf telemetry."""

    def __init__(
        self,
        settings: OtelTapHttpProtobufReceiverSettings,
        *,
        logger: logging.Logger | None = None,
    ) -> None:
        self._settings = settings
        self._logger = logger or logging.getLogger(__name__)
        self._lifecycle_lock = asyncio.Lock()
        self._handle: int | None = None
        self._http_port: int | None = None
        self._poll_tasks: list[asyncio.Task[None]] = []
        self._init_channels()

    def _init_channels(self) -> None:
        self._traces_channel = _MessageChannel[ResourceSpans, Span]()
        self._logs_channel = _MessageChannel[ResourceLogs, LogRecord]()
        self._metrics_channel = _MessageChannel[ResourceMetrics, Metric]()

    @property
    def http_port(self) -> int | None:
        """The actual listening port, or None when the receiver is not running."""
        return self._http_port

    async def __aenter__(self) -> OtelTapHttpProtobufReceiver:
        return await self.start()

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        await self.stop()

    async def start(self) -> OtelTapHttpProtobufReceiver:
        """Starts the HTTP/Protobuf receiver."""
        async with self._lifecycle_lock:
            if self._handle is not None:
                return self

            starting = asyncio.create_task(asyncio.to_thread(self._start_native))
            try:
                handle, port = await asyncio.shield(starting)
            except asyncio.CancelledError:
                try:
                    handle, _ = await starting
                except OtelTapInitializationError:
                    pass
                else:
                    await asyncio.to_thread(OtelTapCore.oteltap_stop_receiving, handle)
                raise

            if self._traces_channel.closed:
                self._init_channels()
            self._handle, self._http_port = handle, port
            self._poll_tasks = [
                asyncio.create_task(self._poll(
                    handle, OtelTapCore.oteltap_poll_trace, ResourceSpans.FromString,
                    self._traces_channel, "scope_spans", "spans",
                )),
                asyncio.create_task(self._poll(
                    handle, OtelTapCore.oteltap_poll_log, ResourceLogs.FromString,
                    self._logs_channel, "scope_logs", "log_records",
                )),
                asyncio.create_task(self._poll(
                    handle, OtelTapCore.oteltap_poll_metric, ResourceMetrics.FromString,
                    self._metrics_channel, "scope_metrics", "metrics",
                )),
            ]
        return self

    def _start_native(self) -> tuple[int, int]:
        settings = self._settings
        if not 0 <= settings.http_port <= 65535:
            raise ValueError("http_port must be between 0 and 65535")

        flags = OtelTapFlags.NONE
        if settings.print_traces_as_ndjson:
            flags |= OtelTapFlags.PRINT_TRACES_AS_NDJSON
        if settings.print_logs_as_ndjson:
            flags |= OtelTapFlags.PRINT_LOGS_AS_NDJSON
        if settings.print_metrics_as_ndjson:
            flags |= OtelTapFlags.PRINT_METRICS_AS_NDJSON
        if settings.listen_on_all_interfaces:
            flags |= OtelTapFlags.LISTEN_ON_ALL_INTERFACES

        status, handle = OtelTapCore.oteltap_start_receiving_http_protobuf(
            settings.http_port,
            flags,
            settings.reemit_traces_to_url,
            settings.reemit_logs_to_url,
            settings.reemit_metrics_to_url,
        )
        if status != OtelTapStatus.OK:
            message = (
                f"Port {settings.http_port} is already in use."
                if status == OtelTapStatus.PORT_TAKEN
                else f"oteltap_start_receiving_http_protobuf() failed. Error code: {status}"
            )
            raise OtelTapInitializationError(message, status)

        status, port = OtelTapCore.oteltap_get_port(handle)
        if status != OtelTapStatus.OK:
            OtelTapCore.oteltap_stop_receiving(handle)
            raise OtelTapInitializationError(f"oteltap_get_port() failed. Error code: {status}", status)
        return handle, port

    async def stop(self) -> None:
        """Stops the receiver, closes its streams, and resolves pending waits with None."""
        async with self._lifecycle_lock:
            handle = self._handle
            if handle is None:
                return
            self._handle = self._http_port = None
            self._traces_channel.close()
            self._logs_channel.close()
            self._metrics_channel.close()

            stopping = asyncio.create_task(self._stop_native(handle))
            try:
                await asyncio.shield(stopping)
            except asyncio.CancelledError:
                await stopping
                raise

    async def _stop_native(self, handle: int) -> None:
        # Native stop frees poll buffers. Let in-flight polls finish copying them first.
        await asyncio.gather(*self._poll_tasks, return_exceptions=True)
        self._poll_tasks.clear()
        status = await asyncio.to_thread(OtelTapCore.oteltap_stop_receiving, handle)
        if status != OtelTapStatus.OK:
            self._logger.warning("oteltap_stop_receiving() failed. Error code: %s", status)

    def stream_traces(self) -> AsyncIterator[ResourceSpans]:
        """Subscribes immediately to spans grouped by resource and instrumentation scope."""
        return self._traces_channel.stream()

    def stream_logs(self) -> AsyncIterator[ResourceLogs]:
        """Subscribes immediately to log records grouped by resource and instrumentation scope."""
        return self._logs_channel.stream()

    def stream_metrics(self) -> AsyncIterator[ResourceMetrics]:
        """Subscribes immediately to metrics grouped by resource and instrumentation scope."""
        return self._metrics_channel.stream()

    def await_trace(self, predicate: Predicate[Span], timeout: float | None = None) -> asyncio.Future[Span | None]:
        """Registers a predicate taking (span, resource, scope); resolves to None on stop."""
        return self._traces_channel.wait_for(predicate, timeout)

    def await_log(self, predicate: Predicate[LogRecord], timeout: float | None = None) -> asyncio.Future[LogRecord | None]:
        """Registers a predicate taking (log, resource, scope); resolves to None on stop."""
        return self._logs_channel.wait_for(predicate, timeout)

    def await_metric(self, predicate: Predicate[Metric], timeout: float | None = None) -> asyncio.Future[Metric | None]:
        """Registers a predicate taking (metric, resource, scope); resolves to None on stop."""
        return self._metrics_channel.wait_for(predicate, timeout)

    async def _poll(
        self,
        handle: int,
        poll: Callable[[int, int], tuple[int, bytes | None]],
        parse: Callable[[bytes], G],
        channel: _MessageChannel[G, T],
        scopes_field: str,
        items_field: str,
    ) -> None:
        try:
            while self._handle == handle:
                status, data = await asyncio.to_thread(poll, handle, _POLL_INTERVAL_MS)
                if self._handle != handle:
                    break
                if status != OtelTapStatus.OK:
                    raise OtelTapPollingError(f"{poll.__name__}() failed. Error code: {status}", status)
                if data is not None:
                    group = parse(data)
                    resource = group.resource if group.HasField("resource") else None
                    channel.write(group, (
                        (item, resource, scoped.scope if scoped.HasField("scope") else None)
                        for scoped in getattr(group, scopes_field)
                        for item in getattr(scoped, items_field)
                    ))
        except Exception:
            self._logger.exception("Failed to poll telemetry")
        finally:
            channel.close()
