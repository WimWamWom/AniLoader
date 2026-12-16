#!/bin/bash
set -e

# Start a virtual framebuffer so patchright/Chromium can run with headless=False
# (required for CAPTCHA solving via playwright_get_page_url).
# Screen resolution 1280x720 is enough; colour depth 24 is standard.
Xvfb :99 -screen 0 1280x720x24 -nolisten tcp -ac &
XVFB_PID=$!

# Export the display so every child process (including aniworld → patchright → Chromium)
# picks it up automatically.
export DISPLAY=:99

# Wait until Xvfb is ready before starting the app.
XVFB_READY=0
for i in $(seq 1 20); do
    if xdpyinfo -display :99 >/dev/null 2>&1; then
        XVFB_READY=1
        break
    fi
    sleep 0.5
done

if [ "$XVFB_READY" -eq 0 ]; then
    echo "ERROR: Xvfb failed to start within 10s – aborting." >&2
    exit 1
fi

echo "Xvfb started (PID $XVFB_PID, DISPLAY=:99)"

# Watchdog: restart Xvfb automatically if it crashes.
# Runs in the background for the lifetime of the container.
(
    while true; do
        if ! kill -0 "$XVFB_PID" 2>/dev/null; then
            echo "WARN: Xvfb crashed – restarting …" >&2
            Xvfb :99 -screen 0 1280x720x24 -nolisten tcp -ac &
            XVFB_PID=$!
            # Wait until the new instance is ready before continuing
            for i in $(seq 1 20); do
                if xdpyinfo -display :99 >/dev/null 2>&1; then
                    echo "Xvfb restarted (PID $XVFB_PID)" >&2
                    break
                fi
                sleep 0.5
            done
        fi
        sleep 5
    done
) &

# ---------------------------------------------------------------------------
# Rechte abgeben: PUID/PGID gesetzt → AniLoader läuft als dieser Benutzer.
# Xvfb bleibt root (läuft mit -ac, jeder Benutzer darf sich verbinden).
# ---------------------------------------------------------------------------
# Einstellungen aus der Web-UI (Einstellungen → System → Benutzer & Rechte)
# haben Vorrang vor den Umgebungsvariablen. Leer = Umgebungsvariable bzw. root.
CFG_PUID=""; CFG_PGID=""; CFG_UMASK=""; CFG_FIX_PERMISSIONS="false"; CFG_MEDIA_DIRS=""
if [ -f /app/data/config.yaml ]; then
    # Ausgabe ist mit shlex.quote maskiert; nur CFG_-Zuweisungen übernehmen.
    eval "$(python -I /app/app/boot_permissions.py /app/data/config.yaml 2>/dev/null | grep -E '^CFG_[A-Z_]+=')"
fi
[ -n "${CFG_PUID}" ] && PUID="${CFG_PUID}"
[ -n "${CFG_PGID}" ] && PGID="${CFG_PGID}"
[ -n "${CFG_UMASK}" ] && UMASK="${CFG_UMASK}"
[ "${CFG_FIX_PERMISSIONS}" = "true" ] && FIX_PERMISSIONS=true

umask "${UMASK:-022}"

if [ -n "${PUID}" ] && [ "${PUID}" != "0" ]; then
    PGID="${PGID:-${PUID}}"
    case "${PUID}${PGID}" in
        *[!0-9]*) echo "ERROR: PUID/PGID müssen Zahlen sein (PUID=${PUID}, PGID=${PGID})" >&2; exit 1 ;;
    esac

    APP_HOME=/home/aniloader
    mkdir -p "${APP_HOME}"

    # Eigene Daten (DB, Config, Logs) und die Python-Pakete gehören dem Benutzer –
    # Letzteres, damit das aniworld-Update aus der Web-UI ohne root klappt.
    # Die Medienordner werden NICHT rekursiv umgestellt (können riesig sein / Netzlaufwerk).
    chown -R "${PUID}:${PGID}" /app/data /opt/python "${APP_HOME}" 2>/dev/null || \
        echo "WARN: chown von /app/data bzw. /opt/python teilweise fehlgeschlagen" >&2

    MEDIA_DIRS="/app/Downloads
/app/Anime
/app/Serien
/app/Anime-Filme
/app/Serien-Filme
${CFG_MEDIA_DIRS}"
    printf '%s\n' "$MEDIA_DIRS" | sort -u | while IFS= read -r dir; do
        [ -n "$dir" ] && [ -d "$dir" ] || continue
        if [ "${FIX_PERMISSIONS:-false}" = "true" ]; then
            # Einmalig nach dem Umstieg von root: bestehende Serienordner/Dateien
            # übernehmen, sonst kann AniLoader dort keine neuen Folgen ablegen.
            echo "FIX_PERMISSIONS: übernehme $dir rekursiv für ${PUID}:${PGID} …"
            chown -R "${PUID}:${PGID}" "$dir" 2>/dev/null || \
                echo "WARN: chown -R $dir teilweise fehlgeschlagen" >&2
            continue
        fi
        if ! setpriv --reuid="${PUID}" --regid="${PGID}" --clear-groups test -w "$dir"; then
            # Nur den Ordner selbst übernehmen, nicht den Inhalt.
            chown "${PUID}:${PGID}" "$dir" 2>/dev/null || \
                echo "WARN: $dir ist für ${PUID}:${PGID} nicht beschreibbar – Rechte auf dem Host prüfen" >&2
        fi
    done

    echo "Starte AniLoader als ${PUID}:${PGID} (UMASK ${UMASK:-022})"
    export HOME="${APP_HOME}"
    exec setpriv --reuid="${PUID}" --regid="${PGID}" --clear-groups "$@"
fi

echo "Starte AniLoader als root (PUID/PGID nicht gesetzt)"
exec "$@"
