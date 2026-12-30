#!/usr/bin/env bash
set -Eeuo pipefail

# Classic VNC authentication uses at most eight characters. Don't pretend that a
# longer password strengthens this protocol. The host mappings are loopback-only.
if [[ ! "${VNC_PASSWORD:-}" =~ ^[A-Za-z0-9]{8}$ || "${VNC_PASSWORD:-}" == password || "${VNC_PASSWORD:-}" == 12345678 ]]; then
    echo "Set VNC_PASSWORD to eight random alphanumeric characters in .env." >&2
    exit 2
fi
SPARKY_TOKEN="${SPARKY_TOKEN:-}"
if [[ "${#SPARKY_TOKEN}" -lt 24 ]]; then
    echo "Set SPARKY_TOKEN to a random token with at least 24 characters in .env." >&2
    exit 2
fi
if [[ ! "${VNC_RESOLUTION:-1280x720}" =~ ^[0-9]{3,4}x[0-9]{3,4}$ ]]; then
    echo "VNC_RESOLUTION must be WIDTHxHEIGHT." >&2
    exit 2
fi
export XDG_RUNTIME_DIR="/tmp/ifart-runtime"
umask 077
mkdir -p "$XDG_RUNTIME_DIR" "$HOME/.local/state/ifart"
chmod 700 "$XDG_RUNTIME_DIR"
export XAUTHORITY="$XDG_RUNTIME_DIR/Xauthority"
touch "$XAUTHORITY"
xauth -f "$XAUTHORITY" add "$DISPLAY" MIT-MAGIC-COOKIE-1 "$(mcookie)"
printf '%s\n' "$VNC_PASSWORD" | tigervncpasswd -f > "$XDG_RUNTIME_DIR/vnc.pass"
chmod 600 "$XDG_RUNTIME_DIR/vnc.pass"

pids=()
cleanup() {
    trap - EXIT INT TERM
    for pid in "${pids[@]}"; do kill "$pid" 2>/dev/null || true; done
    wait || true
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
# Keep API and UI credentials out of desktop and proxy process environments.
without_keys=(env -u GOOGLE_API_KEY -u GEMINI_API_KEY -u SPARKY_TOKEN -u VNC_PASSWORD)

"${without_keys[@]}" Xtigervnc "$DISPLAY" \
    -rfbport 5901 -geometry "${VNC_RESOLUTION:-1280x720}" -depth 24 \
    -localhost yes -SecurityTypes VncAuth -PasswordFile "$XDG_RUNTIME_DIR/vnc.pass" \
    -auth "$XAUTHORITY" -nolisten tcp &
pids+=("$!")
for _ in $(seq 1 50); do
    if xdpyinfo >/dev/null 2>&1; then break; fi
    if ! kill -0 "${pids[0]}" 2>/dev/null; then
        echo "VNC server failed before display became ready." >&2; exit 1
    fi
    sleep .2
done
xdpyinfo >/dev/null 2>&1 || { echo "X display failed readiness check." >&2; exit 1; }

"${without_keys[@]}" dbus-run-session -- xfce4-session &
pids+=("$!")
"${without_keys[@]}" websockify --web /usr/share/novnc 0.0.0.0:6901 127.0.0.1:5901 &
pids+=("$!")
if [[ "${VNC_NATIVE:-0}" == 1 ]]; then
    "${without_keys[@]}" socat TCP-LISTEN:5902,bind=0.0.0.0,reuseaddr,fork TCP:127.0.0.1:5901 &
    pids+=("$!")
fi
python /opt/ifart/sparky.py --bind 0.0.0.0 --port 6902 --history "$HOME/.local/state/ifart/history.json" &
pids+=("$!")

# Optional compatibility autostart: objective is passed as one literal argument.
# No default objective means the desktop remains idle until the user submits a task.
if [[ -n "${AGENT_OBJECTIVE:-}" ]]; then
    for _ in $(seq 1 50); do
        if xprop -root _NET_SUPPORTING_WM_CHECK 2>/dev/null | grep -q "window id # 0x"; then break; fi
        sleep .2
    done
    if xprop -root _NET_SUPPORTING_WM_CHECK 2>/dev/null | grep -q "window id # 0x"; then
        dbus-run-session -- xfce4-terminal --disable-server --hold -x python /opt/ifart/agent.py --objective "$AGENT_OBJECTIVE" &
    else
        echo "Window manager not ready; optional objective was not started. Use Sparky or the CLI." >&2
    fi
fi
echo "Desktop and Sparky started. Open loopback host ports 6901 and 6902."
status=0
wait -n "${pids[@]}" || status=$?
echo "A desktop service stopped (status $status); shutting down." >&2
exit 1

