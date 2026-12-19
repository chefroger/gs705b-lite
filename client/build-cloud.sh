#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
version=${1:-1}
[[ $version =~ ^[1-9][0-9]*$ ]] || { echo "Specify a positive OTA version." >&2; exit 2; }
mkdir -p -m 0700 ../.local
public_key=$(go run ./cmd/ota-release -key ../.local/signing.seed -init)
GOOS=linux GOARCH=arm GOARM=7 CGO_ENABLED=0 go build -trimpath \
    -ldflags "-s -w -X main.buildVersion=$version -X main.otaPublicKey=$public_key" \
    -o gs705b-ai-cloud .
