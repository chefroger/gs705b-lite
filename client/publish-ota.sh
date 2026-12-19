#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
if [[ $# != 1 || ! $1 =~ ^[1-9][0-9]*$ ]]; then
    echo "用法：$0 <整数版本号>" >&2
    exit 2
fi
version=$1
source ../.local/deploy.env
target=${GS705B_SSH_TARGET:?Set GS705B_SSH_TARGET in .local/deploy.env}
remote_dir=${GS705B_REMOTE_DIR:?Set GS705B_REMOTE_DIR in .local/deploy.env}
[[ $remote_dir =~ ^/[a-zA-Z0-9_./-]+$ ]]
signing_key=../.local/signing.seed
test -s "$signing_key"
work=$(mktemp -d)
remote_stage=
cleanup() {
    if [[ -n $remote_stage ]]; then
        ssh -o BatchMode=yes "$target" "rm -f '$remote_stage'/*; rmdir '$remote_stage'" || true
    fi
    rm -rf "$work"
}
trap cleanup EXIT
public_key=$(go run ./cmd/ota-release -key "$signing_key" -init)
GOOS=linux GOARCH=arm GOARM=7 CGO_ENABLED=0 go build -trimpath \
    -ldflags "-s -w -X main.buildVersion=$version -X main.otaPublicKey=$public_key" \
    -o "$work/gs705b-ai-cloud" .
go run ./cmd/ota-release -key "$signing_key" -version "$version" -out "$work/release" "$work/gs705b-ai-cloud"

remote_stage=$(ssh -o BatchMode=yes "$target" "mktemp -d '$remote_dir/runtime/releases/.incoming.XXXXXXXX'")
tar -C "$work/release" -cf - . |
    ssh -o BatchMode=yes "$target" "tar --no-same-owner -xf - -C '$remote_stage'"
ssh -o BatchMode=yes "$target" "python3 - '$remote_stage'" <<'PY'
import base64
import hashlib
import json
import os
import re
import sys
from pathlib import Path

def payload(location):
    return json.loads(base64.b64decode(json.loads(location.read_bytes())["payload"]))

stage = Path(sys.argv[1])
published = stage.parent
manifest = payload(stage / "manifest.json")
digest = manifest["sha256"]
if not re.fullmatch(r"[0-9a-f]{64}", digest):
    raise SystemExit("Invalid release digest")
binary = stage / (digest + ".bin")
if hashlib.sha256(binary.read_bytes()).hexdigest() != digest:
    raise SystemExit("Upload checksum mismatch")
current = published / "manifest.json"
if current.exists():
    previous = payload(current)
    if previous == manifest:
        print(f"OTA {manifest['version']} already published")
        raise SystemExit(0)
    if manifest["version"] <= previous["version"]:
        raise SystemExit("OTA version must increase")
os.replace(binary, published / binary.name)
os.replace(stage / "manifest.json", current)
print(f"Published OTA {manifest['version']}")
PY
cp "$work/gs705b-ai-cloud" .gs705b-ai-cloud.new
mv -f .gs705b-ai-cloud.new gs705b-ai-cloud
