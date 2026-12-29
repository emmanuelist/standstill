#!/usr/bin/env bash
# Builds virtax's machine monitor with Standstill's hold in it, from virtax's own source: built/virtax-vmm.
set -euo pipefail
cd "$(dirname "$0")/.."
version=0.1.26
[ -d src ] || git clone -q --depth 1 --branch "v$version" https://github.com/boxd-sh/virtax src
git -C src checkout -q -- .
python3 monitor/apply.py src
cd src
./setup --release
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH" VIRTAX_RELEASE=$version VIRTAX_COMMIT=$(git rev-parse HEAD)
cargo build --release --locked --package virtax-vmm --bin virtax-vmm
install -D target/release/virtax-vmm ../built/virtax-vmm
