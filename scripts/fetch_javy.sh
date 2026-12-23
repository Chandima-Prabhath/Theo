#!/usr/bin/env bash
# Install the Javy compiler (JavaScript -> WebAssembly) for Theo's run_js tool.
#
#   scripts/fetch_javy.sh               download, verify against the pinned sha256, install
#   scripts/fetch_javy.sh --print-sha   download and only print the sha256 (use this once to pin a release)
#
# The binary is NOT vendored in the repo. A download is installed only if its sha256 matches a line in
# theo/computer/javy.sha256 ("<sha256>  <asset file name>"). If your architecture has no pin yet, run
# --print-sha on a machine you trust, check the hash against the release page, and add the line.
#
# Pinned to Javy v9.1.0; asset names are javy-<arm|x86_64>-linux-<version>.gz ("arm" = aarch64).
# To move to another release, set JAVY_VERSION, run --print-sha, check it against the release page, add the pin.
# Manual fallback: build from source (https://github.com/bytecodealliance/javy, `cargo build -p javy-cli --release`)
# and copy the binary to theo/computer/bin/javy, or point JAVY_PATH at it in .env.
set -euo pipefail

VERSION="${JAVY_VERSION:-v9.1.0}"
HERE="$(cd "$(dirname "$0")/.." && pwd)"
PINS="$HERE/theo/computer/javy.sha256"
DEST="$HERE/theo/computer/bin"

case "$(uname -m)" in
  x86_64|amd64)  ARCH="x86_64" ;;
  aarch64|arm64) ARCH="arm" ;;
  *) echo "unsupported architecture: $(uname -m)" >&2; exit 1 ;;
esac
ASSET="${JAVY_ASSET:-javy-${ARCH}-linux-${VERSION}.gz}"
URL="https://github.com/bytecodealliance/javy/releases/download/${VERSION}/${ASSET}"

TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
echo "downloading $URL"
curl -fsSL "$URL" -o "$TMP/$ASSET"
GOT="$(sha256sum "$TMP/$ASSET" | cut -d' ' -f1)"

if [ "${1:-}" = "--print-sha" ]; then
  echo "$GOT  $ASSET"
  exit 0
fi

WANT="$(grep -E "[[:space:]]${ASSET}\$" "$PINS" 2>/dev/null | cut -d' ' -f1 || true)"
if [ -z "$WANT" ]; then
  echo "no pinned sha256 for $ASSET in $PINS." >&2
  echo "download hash: $GOT" >&2
  echo "Verify it against the release page, then add the line '$GOT  $ASSET' to the pins file and run this again." >&2
  exit 2
fi
if [ "$WANT" != "$GOT" ]; then
  echo "SHA256 MISMATCH for $ASSET: pinned $WANT, downloaded $GOT. Not installing." >&2
  exit 3
fi

mkdir -p "$DEST"
gunzip -c "$TMP/$ASSET" > "$DEST/javy"
chmod 755 "$DEST/javy"
echo "installed $("$DEST/javy" --version 2>/dev/null || echo javy) at $DEST/javy"
