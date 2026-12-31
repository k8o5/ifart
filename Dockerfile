FROM debian:13-slim

LABEL org.opencontainers.image.title="iFart / Sparky"
ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    DISPLAY=:1 XDG_SESSION_TYPE=x11 \
    XDG_RUNTIME_DIR=/tmp/ifart-runtime XAUTHORITY=/tmp/ifart-runtime/Xauthority \
    HOME=/home/ifart USER=ifart \
    VIRTUAL_ENV=/opt/ifart/venv
ENV PATH="/opt/ifart/venv/bin:$PATH"

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates dbus-x11 firefox-esr fonts-dejavu-core socat \
    novnc websockify tigervnc-standalone-server tigervnc-tools \
    xfce4 xfce4-terminal thunar xauth x11-utils xclip scrot \
    python3 python3-venv python3-tk curl util-linux tini \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --shell /bin/bash ifart \
    && mkdir -p /opt/ifart \
    && python3 -m venv /opt/ifart/venv

WORKDIR /opt/ifart
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY agent.py sparky.py startup.sh ./
COPY web/ ./web/
RUN chmod 755 /opt/ifart/startup.sh \
    && mkdir -p /home/ifart/.local/state/ifart /home/ifart/.config/xfce4 \
    && chown -R ifart:ifart /home/ifart

# Keep installed code root-owned but run desktop tools in a writable home.
WORKDIR /home/ifart
USER ifart
EXPOSE 6901 6902
HEALTHCHECK --interval=10s --timeout=3s --start-period=45s \
    CMD curl -fsS http://127.0.0.1:6901/vnc.html >/dev/null && curl -fsS http://127.0.0.1:6902/ >/dev/null || exit 1
ENTRYPOINT ["/usr/bin/tini","--","/opt/ifart/startup.sh"]

