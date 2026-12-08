#!/usr/bin/env bash
# Run from the Flower Delivery Git checkout.
set -eu

case "${1:-}" in
  before) revision=11afadf ;;
  after)  revision=88a794f ;;
  *) echo "Usage: bash trivy-demo.sh before|after" >&2; exit 2 ;;
esac

root=$(git rev-parse --show-toplevel)
sample=$(mktemp -d)
trap 'rm -rf "$sample"' EXIT
source_file="$revision:frontend/Dockerfile"
git -C "$root" show "$source_file" > "$sample/Dockerfile"
echo "Checking $source_file"
flags=(--quiet --skip-version-check --skip-check-update
       --severity HIGH,CRITICAL --exit-code 1)
if command -v trivy >/dev/null &&
   trivy --version | grep -Fxq 'Version: 0.69.3'; then
  trivy --cache-dir "$sample/cache" config "${flags[@]}" "$sample"
else
  docker run --rm -v "$sample:/scan:ro" aquasec/trivy:0.69.3 \
    config "${flags[@]}" /scan
fi
