# OtelTap-Python

**OtelTap** is a Python client library that wraps [OtelTap-Rust](https://github.com/OtelTap/OtelTap-Rust)'s embeddable OTLP (OpenTelemetry Protocol) receiver, giving Python tests an idiomatic, `async`/`async for`-based API to **await and assert on real telemetry** (traces, logs, metrics) emitted by the system under test — instead of guessing timing or mocking the OTel SDK.

[![Python package](https://github.com/OtelTap/OtelTap-Python/actions/workflows/python-package.yml/badge.svg)](https://github.com/OtelTap/OtelTap-Python/actions/workflows/python-package.yml)
[![PyPI](https://img.shields.io/pypi/v/oteltap.svg)](https://pypi.org/project/oteltap/)

## Built for agentic AI development

OtelTap is designed with **AI coding agents ("copilots") as first-class users**, not just an afterthought. Telemetry is one of the richest sources of ground truth about what a system actually did — far more reliable than logs alone or guessing from source code — and OtelTap is built so an agent can close the loop on its own, without a human relaying data back and forth:

1. **Run** an integration/e2e test (or the CLI) that exercises the system under test.
2. **See telemetry instantly** in the console as NDJSON, right in the same tool-call output the agent already reads — no separate viewer, no polling a dashboard, no screenshots.
3. **Infer** what actually happened — which spans fired, what attributes/status/errors show up, what got logged, what metrics moved — directly from that structured output.
4. **Apply code changes** based on that evidence, immediately, and re-run to verify — all within the same agentic loop, with re-emission ensuring humans watching the normal observability stack still see the exact same picture.

## Why

When testing a service that emits OpenTelemetry data, you usually want to:

1. Spin up a lightweight OTLP endpoint the service can point at.
2. Wait for a specific span/log/metric to show up, then assert on its contents.
3. Still let the data flow through to your normal observability stack, so you don't lose visibility while testing.
4. See what's coming through, right in the test/CI console, without attaching a separate viewer.

`OtelTapHttpProtobufReceiver` does all of this from plain Python:

- **Receives** OTLP/HTTP (protobuf) traces, logs, and metrics on a local port.
- Lets you **await** an individual span, log record, or metric using a predicate that also receives its resource and instrumentation scope, or **stream** complete resource groups.
- **Prints incoming telemetry as NDJSON**, one line per span, log record, or metric with its resource and scope (for example, `{"resource":...,"scope":...,"span":...}`).
- **Re-emits** telemetry to another OTLP/HTTP(S) endpoint, preserving request headers such as authorization. HTTPS uses public trust roots.

## How it works

The native `oteltap_core` library listens on loopback by default and handles OTLP/HTTP requests at `/v1/traces`, `/v1/logs`, and `/v1/metrics`. It also handles console printing and re-emission. Python polls the library via `ctypes`, sends each resource group to stream subscribers, and checks pending predicates against individual items.

> **Transport:** Use OTLP/HTTP protobuf (`Content-Type: application/x-protobuf`). Request bodies can be uncompressed or gzip-compressed (`Content-Encoding: gzip`). Other encodings return `415 Unsupported Media Type`. OTLP/gRPC and OTLP/HTTP JSON are not supported.

## Installation

OtelTap is available on [PyPI](https://pypi.org/project/oteltap/) as the [`oteltap`](https://pypi.org/project/oteltap/) package. pip selects the wheel for your Python's platform and architecture, and each wheel bundles the matching native library. Installing a wheel does not require Rust.

| Platform | Architectures |
|---|---|
| Windows | x86-64, ARM64 |
| macOS 11 or later | x86-64, ARM64 (Apple Silicon) |
| Linux with glibc 2.28 or later | x86-64, ARM64 |

```sh
pip install oteltap
```

Releases publish wheels only. To build for another platform, see [Building from source](#prerequisites--building-from-source).

## Usage

```python
import asyncio
from oteltap import OtelTapHttpProtobufReceiver, OtelTapHttpProtobufReceiverSettings

async def main():
    settings = OtelTapHttpProtobufReceiverSettings(
        http_port=0,  # Default: let the OS choose a free port.
        listen_on_all_interfaces=False,
        print_traces_as_ndjson=True,
        print_logs_as_ndjson=True,
        print_metrics_as_ndjson=True,
        reemit_traces_to_url="http://localhost:14318/v1/traces",
        reemit_logs_to_url="http://localhost:14318/v1/logs",
        reemit_metrics_to_url="http://localhost:14318/v1/metrics",
    )

    async with OtelTapHttpProtobufReceiver(settings) as receiver:
        checkout = receiver.await_trace(lambda span, resource, scope: span.name == "checkout", timeout=5)
        traces = receiver.stream_traces()
        # ... point the system under test at f"http://127.0.0.1:{receiver.http_port}" and exercise it ...
        span = await checkout
        assert span is not None
        resource_spans = await anext(traces)

asyncio.run(main())
```

| Member | Purpose |
|---|---|
| `OtelTapHttpProtobufReceiver(settings)` + `start()` / `async with ...` | Starts on `settings.http_port`. If the port is taken, `OtelTapInitializationError.status_code` is `OtelTapStatus.PORT_TAKEN`. |
| `http_port` | The actual listening port, including the one assigned when settings specify `0`. `None` when stopped. |
| `stream_traces()` / `stream_logs()` / `stream_metrics()` | Subscribes immediately and yields `ResourceSpans` / `ResourceLogs` / `ResourceMetrics`, even if iteration starts later. |
| `await_trace(predicate, timeout=None)` / `await_log(...)` / `await_metric(...)` | Registers immediately and returns a Future for the first matching `Span` / `LogRecord` / `Metric`. Each item fulfills at most one waiter: the earliest matching one. A timeout raises `asyncio.TimeoutError`. |
| `stop()` / `__aexit__` | Stops the receiver, ends streams, and resolves pending waits with `None`. |

Predicates take `(item, resource, scope)`. Resource and scope are `None` when omitted by the sender. All messages are standard [`opentelemetry-proto`](https://pypi.org/project/opentelemetry-proto/) generated types.

## Command-line interface

For quick manual checks (or shell scripts/CI steps) that don't need the full Python API, OtelTap also ships a CLI:

```sh
# Listen on the default OTLP/HTTP port (4318), printing all telemetry as NDJSON until Ctrl+C:
oteltap

# Listen on a specific port, and exit 0 as soon as a matching span/log/metric is seen:
oteltap --port 4318 --await-span "(checkout|payment)"
oteltap --await-log "user .* logged in"
oteltap --await-metric "request_count"

# Ask the OS for a free port and print the actual listening port:
oteltap --port 0

# Listen on all IPv4 interfaces instead of only on loopback:
oteltap --listen-on-all-interfaces
```

`--await-span`/`--await-log`/`--await-metric` each take a regex; if several are given, the CLI exits as soon as *any one* of them matches. With none given, it runs until manually interrupted.

## Prerequisites & building from source

- Python 3.10+.
- [Rust toolchain](https://rustup.rs/) **1.88 or newer** is only required to build `oteltap_core` yourself (the published package bundles prebuilt binaries).
- A checkout of **[OtelTap-Rust](https://github.com/OtelTap/OtelTap-Rust) as a sibling directory** to this repo — i.e. both `OtelTap-Rust/` and `OtelTap-Python/` under the same parent folder — if you need to rebuild `oteltap_core` from source.

```
some-parent-folder/
├── OtelTap-Rust/       <-- clone here
└── OtelTap-Python/     <-- this repo
```

Build the native library and drop it into place:

```sh
cd ../OtelTap-Rust
git checkout --detach 4ce8c220cd3eb46b316dd272274aa10f92f08076
cargo build --locked --release -p oteltap-core
```

Then copy the resulting binary (`oteltap_core.dll` / `liboteltap_core.so` / `liboteltap_core.dylib`, depending on OS) from the Rust workspace's `target/release/` into `src/oteltap/native/` in this repo. Older core binaries return individual items instead of resource groups and are not compatible.

Install the Python package in editable mode:

```sh
pip install -e .
```

## Project layout

```
OtelTap-Python/
├── pyproject.toml
└── src/
    └── oteltap/
        ├── oteltap_core.py                          # ctypes P-Invoke surface over the native oteltap_core lib
        ├── oteltap_http_protobuf_receiver.py         # Public API: start/stop, stream_*, await_*
        ├── oteltap_http_protobuf_receiver_settings.py # Settings dataclass passed to the receiver
        ├── exceptions.py                              # OtelTapError, OtelTapInitializationError, OtelTapPollingError
        ├── _message_channel.py                        # Internal pub/sub + predicate-await mechanism
        ├── __main__.py                                # `python -m oteltap` / `oteltap` CLI entry point
        └── native/                                    # Bundled prebuilt oteltap_core binary (per OS)
```

## Status

This is an early-stage project; the public API and error codes may still change.

## Contributing

Is very much welcomed.