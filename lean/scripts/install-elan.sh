#!/usr/bin/env bash
# Install elan, at a pinned version checked against its SHA-256, and the Lean toolchain that
# lean/lean-toolchain names (docs/IMPLEMENTATION_NOTES.md, D59). Run it from the repository's top
# folder. It installs into ELAN_HOME (default ~/.elan) and leaves the shell's PATH alone.
#
# elan's own elan-init.sh downloads whatever release is the latest, so pinning that script would
# pin nothing that runs; this takes the release archive of one version instead, and checks it
# before running the installer inside it. elan then installs the toolchain from Lean's releases.
set -euo pipefail

version=v4.5.0   # tag commit 36ddaff586712bd1b667caf5ee2a55137eb5a89a, released 30 Nov 2026
sha256=797beeb1244d07a6887942f85b32b5c03339c5a69adbb24ffa6ca747eb6bd5e4   # elan-x86_64-unknown-linux-gnu.tar.gz
url="https://github.com/leanprover/elan/releases/download/${version}/elan-x86_64-unknown-linux-gnu.tar.gz"

[ "$(uname -s)-$(uname -m)" = "Linux-x86_64" ] || { echo "install-elan: x86-64 Linux only" >&2; exit 1; }
[ -f lean/lean-toolchain ] || { echo "install-elan: run from the repository's top folder" >&2; exit 1; }

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
curl --proto '=https' --tlsv1.2 -sSfL --retry 3 "$url" -o "$work/elan.tar.gz"
echo "${sha256}  ${work}/elan.tar.gz" | sha256sum --check --strict --quiet
tar -xzf "$work/elan.tar.gz" -C "$work" elan-init
"$work/elan-init" -y --no-modify-path --default-toolchain none

elan="${ELAN_HOME:-$HOME/.elan}/bin/elan"
"$elan" toolchain install "$(cat lean/lean-toolchain)"
"$elan" --version
