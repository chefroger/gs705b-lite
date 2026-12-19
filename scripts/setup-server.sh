#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
source .local/deploy.env
host=${GS705B_PUBLIC_HOST:?Set GS705B_PUBLIC_HOST in .local/deploy.env}
port=${GS705B_PUBLIC_PORT:-8765}
[[ $host =~ ^[A-Za-z0-9][A-Za-z0-9.-]{0,252}$ && $port =~ ^[0-9]{1,5}$ ]] || {
    echo "Set a DNS name or IPv4 address and a valid TCP port." >&2
    exit 2
}
(( 10#$port > 0 && 10#$port <= 65535 ))
test -s .local/relay.env
export GS705B_PUBLIC_PORT=$port
export GS705B_BIND_ADDRESS=${GS705B_BIND_ADDRESS:-0.0.0.0}
export GS705B_APT_MIRROR=${GS705B_APT_MIRROR:-deb.debian.org}
export GS705B_PIP_INDEX_URL=${GS705B_PIP_INDEX_URL:-https://pypi.org/simple/}
cd server
install -d -m 0750 -o root -g 10001 runtime runtime/tls
install -d -m 0750 -o 10001 -g 10001 runtime/data
install -d -m 0755 runtime/releases runtime/vocab
san=DNS
verify_flag=-verify_hostname
if [[ $host =~ ^[0-9]+(\.[0-9]+){3}$ ]]; then
    san=IP
    verify_flag=-verify_ip
fi
if [[ ! -s runtime/tls/key.pem && ! -s runtime/tls/cert.pem ]]; then
    openssl req -x509 -nodes -newkey rsa:2048 -sha256 -days 1825 \
        -subj "/CN=$host" -addext "subjectAltName=$san:$host" \
        -keyout runtime/tls/key.pem -out runtime/tls/cert.pem
fi
openssl x509 -in runtime/tls/cert.pem -noout -enddate
openssl x509 -in runtime/tls/cert.pem -noout -checkend 86400 >/dev/null
openssl verify -CAfile runtime/tls/cert.pem "$verify_flag" "$host" runtime/tls/cert.pem >/dev/null
chown root:10001 runtime/tls/{key,cert}.pem
chmod 0640 runtime/tls/{key,cert}.pem
if [[ ! -s runtime/robot-token ]]; then
    openssl rand -hex 32 > runtime/robot-token
fi
staged=$(mktemp runtime/relay.env.XXXXXXXX)
trap 'rm -f -- "$staged"' EXIT
awk '!/^[[:space:]]*(export[[:space:]]+)?GS705B_ROBOT_TOKEN[[:space:]]*=/ { print }' ../.local/relay.env > "$staged"
printf '\nGS705B_ROBOT_TOKEN=%s\n' "$(cat runtime/robot-token)" >> "$staged"
chown root:10001 "$staged"
chmod 0640 "$staged"
mv -f "$staged" runtime/relay.env
pin=$(openssl x509 -in runtime/tls/cert.pem -pubkey -noout | openssl pkey -pubin -outform DER | openssl dgst -sha256 -r)
python3 - "$host" "$port" "${pin%% *}" <<'PY'
import json
import re
import sys
from pathlib import Path

host, port, pin = sys.argv[1:]
token = Path("runtime/robot-token").read_text().strip()
if not re.fullmatch(r"[0-9a-f]{64}", token):
    raise SystemExit("Invalid runtime robot token")
bot = {"server_url": f"wss://{host}:{port}/", "token": token, "tls_spki_sha256": pin}
path = Path("runtime/robot.json.new")
path.write_text(json.dumps(bot, indent=2) + "\n")
path.replace("runtime/robot.json")
PY
docker compose -f compose.cloud.yml up -d --build --wait --wait-timeout 60
