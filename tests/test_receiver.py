import asyncio
import gzip
import json
import socket
import sys
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

from oteltap import (
    OtelTapHttpProtobufReceiver,
    OtelTapHttpProtobufReceiverSettings,
    OtelTapInitializationError,
    OtelTapStatus,
)

TIMEOUT = 5


def post(port, signal, body, *, host="127.0.0.1", **headers):
    connection = HTTPConnection(host, port, timeout=TIMEOUT)
    try:
        connection.request("POST", f"/v1/{signal}", body, {"Content-Type": "application/x-protobuf", **headers})
        return connection.getresponse().status
    finally:
        connection.close()


@pytest.mark.parametrize(
    "request_type,signal,kind,group_field,scope_field,item_field",
    [
        (ExportTraceServiceRequest, "traces", "trace", "resource_spans", "scope_spans", "spans"),
        (ExportLogsServiceRequest, "logs", "log", "resource_logs", "scope_logs", "log_records"),
        (ExportMetricsServiceRequest, "metrics", "metric", "resource_metrics", "scope_metrics", "metrics"),
    ],
)
def test_streams_groups_and_matches_oldest_awaiters(
    request_type, signal, kind, group_field, scope_field, item_field,
):
    request = request_type()
    group = getattr(request, group_field).add(schema_url="resource-schema")
    group.resource.attributes.add(key="service.name").value.string_value = "checkout"
    scope = getattr(group, scope_field).add(schema_url="scope-schema")
    scope.scope.name = "test-scope"
    items = getattr(scope, item_field)
    first, second = items.add(), items.add()
    if kind == "log":
        first.body.string_value, second.body.string_value = "first", "second"
    else:
        first.name, second.name = "first", "second"

    async def run():
        async with OtelTapHttpProtobufReceiver(OtelTapHttpProtobufReceiverSettings()) as receiver:
            stream = getattr(receiver, f"stream_{signal}")()
            other_stream = getattr(receiver, f"stream_{signal}")()
            await_item = getattr(receiver, f"await_{kind}")

            def matches(item, resource, scope):
                return resource.attributes[0].value.string_value == "checkout" and scope.name == "test-scope"

            wait_first = await_item(matches, timeout=TIMEOUT)
            wait_second = await_item(matches, timeout=TIMEOUT)
            assert await asyncio.to_thread(post, receiver.http_port, signal, request.SerializeToString()) == 200
            assert await asyncio.gather(wait_first, wait_second) == [first, second]
            streamed = await asyncio.wait_for(anext(stream), TIMEOUT)
            assert streamed == group
            streamed.Clear()
            assert await asyncio.wait_for(anext(other_stream), TIMEOUT) == group

        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(anext(stream), TIMEOUT)

    asyncio.run(run())


def test_gzip_forwarding_and_absent_context(monkeypatch):
    received = []

    class Collector(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            received.append((self.path, self.headers["Authorization"], self.headers["Content-Encoding"], body))
            self.send_response(200)
            self.end_headers()

    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    request = ExportTraceServiceRequest()
    request.resource_spans.add()  # The empty group has a zero-length FFI payload.
    populated = request.resource_spans.add()
    span = populated.scope_spans.add().spans.add(name="without-context")
    body = request.SerializeToString()

    async def run():
        with HTTPServer(("127.0.0.1", 0), Collector) as collector:
            collector.timeout = TIMEOUT
            endpoint = f"http://127.0.0.1:{collector.server_port}/v1/traces"
            settings = OtelTapHttpProtobufReceiverSettings(reemit_traces_to_url=endpoint)
            async with OtelTapHttpProtobufReceiver(settings) as receiver:
                stream = receiver.stream_traces()
                match = receiver.await_trace(
                    lambda item, resource, scope: item == span and resource is None and scope is None,
                    timeout=TIMEOUT,
                )
                serving = asyncio.create_task(asyncio.to_thread(collector.handle_request))
                status = await asyncio.to_thread(
                    post, receiver.http_port, "traces", gzip.compress(body),
                    **{"Content-Encoding": "gzip", "Authorization": "Bearer test"},
                )
                await serving
                assert status == 200
                assert await match == span
                assert await asyncio.wait_for(anext(stream), TIMEOUT) == request.resource_spans[0]
                assert await asyncio.wait_for(anext(stream), TIMEOUT) == populated
                assert received == [("/v1/traces", "Bearer test", None, body)]

    asyncio.run(run())


def test_port_conflict_timeout_and_stop():
    async def run():
        receiver = OtelTapHttpProtobufReceiver(OtelTapHttpProtobufReceiverSettings())
        assert receiver.http_port is None
        async with receiver:
            assert 0 < receiver.http_port <= 65535
            settings = OtelTapHttpProtobufReceiverSettings(http_port=receiver.http_port)
            with pytest.raises(OtelTapInitializationError) as error:
                await OtelTapHttpProtobufReceiver(settings).start()
            assert error.value.status_code == OtelTapStatus.PORT_TAKEN

            pending = receiver.await_log(lambda *_: False)
            with pytest.raises(asyncio.TimeoutError):
                await receiver.await_metric(lambda *_: True, timeout=0.01)
            stream = receiver.stream_logs()
        assert receiver.http_port is None
        assert await asyncio.wait_for(pending, TIMEOUT) is None
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(anext(stream), TIMEOUT)
        async with OtelTapHttpProtobufReceiver(settings) as replacement:
            assert replacement.http_port == settings.http_port
        async with receiver:
            match = receiver.await_trace(lambda *_: True, timeout=TIMEOUT)
            request = ExportTraceServiceRequest()
            span = request.resource_spans.add().scope_spans.add().spans.add(name="after-restart")
            assert await asyncio.to_thread(
                post, receiver.http_port, "traces", request.SerializeToString(),
            ) == 200
            assert await match == span

    asyncio.run(run())


@pytest.mark.parametrize("listen_on_all_interfaces", [False, True])
def test_cli_reports_assigned_port_and_prints_per_span_ndjson(listen_on_all_interfaces):
    args = ["--listen-on-all-interfaces"] if listen_on_all_interfaces else []
    host = "127.0.0.2" if listen_on_all_interfaces else "127.0.0.1"
    if listen_on_all_interfaces:
        with socket.socket() as probe:
            try:
                probe.bind((host, 0))
            except OSError:
                pytest.skip(f"Alternate loopback address {host} is unavailable")

    async def run():
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "oteltap", "--port", "0", "--await-span", "^second$", *args,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            line = await asyncio.wait_for(process.stdout.readline(), TIMEOUT)
            port = int(line.split()[-1])
            request = ExportTraceServiceRequest()
            group = request.resource_spans.add()
            group.resource.attributes.add(key="service.name").value.string_value = "checkout"
            scope = group.scope_spans.add()
            scope.scope.name = "test-scope"
            scope.spans.add(name="first")
            scope.spans.add(name="second")
            assert await asyncio.to_thread(post, port, "traces", request.SerializeToString(), host=host) == 200
            stdout, stderr = await asyncio.wait_for(process.communicate(), TIMEOUT)
            assert process.returncode == 0, stderr.decode()
            rows = [json.loads(line) for line in stdout.splitlines() if line.startswith(b'{"resource":')]
            assert [row["span"]["name"] for row in rows] == ["first", "second"]
            assert all(row["scope"]["name"] == "test-scope" for row in rows)
            assert all(row["resource"]["attributes"][0]["key"] == "service.name" for row in rows)
            lines = stdout.splitlines()
            match_line = lines.index(b"Received a match:")
            assert json.loads(b"\n".join(lines[match_line + 1:]))["name"] == "second"
        finally:
            if process.returncode is None:
                process.kill()
                await process.communicate()

    asyncio.run(run())
