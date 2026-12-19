#!/bin/sh
# Start the GS705B application and recover if an OTA trial fails before audio initializes.
set -eu
app=${GS705B_APP:-/var/upgrade/gs705b-ai}
trial="$app.trial"
previous="$app.previous"

rollback() {
    cat "$trial" > "$app.failed"
    mv -f "$previous" "$app"
    rm -f "$trial" "$app.next"
    sync
    echo "[OTA] Restored previous executable"
}

if [ -f "$trial" ]; then
    rollback
fi

if [ -x "$app.next" ]; then
    candidate=$("$app.next" -version 2>/dev/null || true)
    case "$candidate" in
        ''|*[!0-9]*)
            rm -f "$app.next"
            ;;
        *)
            cp -p "$app" "$previous.tmp"
            mv -f "$previous.tmp" "$previous"
            printf '%s\n' "$candidate" > "$trial.tmp"
            mv -f "$trial.tmp" "$trial"
            sync
            mv -f "$app.next" "$app"
            sync
            GS705B_OTA_TRIAL="$trial" "$app" "$@" || true
            if [ -f "$trial" ]; then
                rollback
            else
                exit 0
            fi
            ;;
    esac
fi

exec "$app" "$@"
