#!/usr/bin/env bash
set -euo pipefail

target=$1
platform_tag=$2
python=/opt/python/cp313-cp313/bin/python

curl --proto '=https' --tlsv1.2 -fsSL https://sh.rustup.rs | sh -s -- -y --profile minimal
"$HOME/.cargo/bin/cargo" build --locked --release -p oteltap-core \
    --manifest-path oteltap-rust/Cargo.toml --target "$target"
cp "oteltap-rust/target/$target/release/liboteltap_core.so" src/oteltap/native/

"$python" -m pip install build
"$python" -m build --wheel --outdir build/unrepaired
auditwheel repair --only-plat --plat "$platform_tag" --wheel-dir dist build/unrepaired/*.whl
"$python" .github/scripts/smoke-wheel.py dist "$platform_tag" liboteltap_core.so
