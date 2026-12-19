#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$0")"
export PATH="/usr/local/bin:/opt/homebrew/bin:$HOME/Library/Android/sdk/platform-tools:$PATH"

for file in gs705b-ai-cloud cloud-start.sh test.sh ../.local/robot.json; do
    test -s "$file"
done

adb get-state
backup="../.local/device-backups/$(date +%Y%m%d-%H%M%S)"
mkdir -p "$backup"
for name in gs705b-ai test.sh gs705b-cloud-start gs705b-cloud.json; do
    if adb shell "test -f /var/upgrade/$name"; then
        adb pull "/var/upgrade/$name" "$backup/$name"
    fi
done
stage=/var/upgrade/.gs705b-cloud-install
adb shell "mkdir '$stage' && chmod 700 '$stage'"
trap 'adb shell "rm -f $stage/gs705b-ai $stage/gs705b-cloud-start $stage/test.sh $stage/gs705b-cloud.json; rmdir $stage" >/dev/null 2>&1 || true' EXIT
adb push gs705b-ai-cloud "$stage/gs705b-ai"
adb push cloud-start.sh "$stage/gs705b-cloud-start"
adb push test.sh "$stage/test.sh"
adb push ../.local/robot.json "$stage/gs705b-cloud.json"
adb shell "
    set -e
    cd /var/upgrade
    chmod 755 '$stage/gs705b-ai' '$stage/gs705b-cloud-start' '$stage/test.sh'
    chmod 600 '$stage/gs705b-cloud.json'
    '$stage/gs705b-ai' -version
    mv -f '$stage/gs705b-cloud.json' gs705b-cloud.json
    mv -f '$stage/gs705b-cloud-start' gs705b-cloud-start
    mv -f '$stage/gs705b-ai' gs705b-ai
    rm -f gs705b-ai.next gs705b-ai.trial gs705b-ai.failed
    mv -f '$stage/test.sh' test.sh
    sync
"
echo "已安装智伴云端客户端。请重启机器人。备份目录 $backup"
