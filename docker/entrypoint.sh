#!/usr/bin/env bash
set -euo pipefail

export DISPLAY="${DISPLAY:-:99}"

# Clean up stale Xvfb lock on container restart
rm -f /tmp/.X99-lock

Xvfb "${DISPLAY}" -screen 0 1280x800x24 -ac +extension GLX +render -noreset >/tmp/xvfb.log 2>&1 &
sleep 1

mkdir -p /app/data /app/browser_profile /app/output /home/jobflow/.fluxbox
cat <<'EOF' > /home/jobflow/.fluxbox/apps
[app] (name=.*) (class=Chromium|chromium|Chromium-browser|Google-chrome|chrome)
  [Position] (UPPERLEFT) {0 0}
  [Dimensions] {1280 800}
[end]
EOF
chown -R jobflow:jobflow /home/jobflow/.fluxbox /app/data /app/browser_profile /app/output 2>/dev/null || true

gosu jobflow fluxbox >/tmp/fluxbox.log 2>&1 &

if [ -z "${VNC_PASSWORD:-}" ]; then
    VNC_PASSWORD="$(python3 -c 'import secrets; print(secrets.token_urlsafe(6)[:8])')"
    echo "================================================================"
    echo "Generated VNC password for noVNC (:6080): ${VNC_PASSWORD}"
    echo "Set VNC_PASSWORD in .env to use a fixed password."
    echo "================================================================"
fi
x11vnc -display "${DISPLAY}" -forever -shared -rfbport 5900 -passwd "${VNC_PASSWORD}" >/tmp/x11vnc.log 2>&1 &

websockify --web=/usr/share/novnc/ 6080 localhost:5900 >/tmp/novnc.log 2>&1 &

echo "Display ${DISPLAY} ready: noVNC listening on port 6080 -> VNC 5900"

if [ -f /app/alembic.ini ]; then
    gosu jobflow alembic upgrade head || true
fi

exec gosu jobflow "$@"
