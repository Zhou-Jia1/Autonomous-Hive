FROM debian:bookworm-slim
LABEL org.opencontainers.image.title="Hive independent assistant desktop" \
      org.opencontainers.image.description="X11, Chromium, terminal and noVNC; independently implemented"
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates chromium xvfb x11vnc novnc openbox xterm xdotool scrot \
    python3 python3-websocket fonts-dejavu-core procps \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 10001 --create-home --shell /bin/sh desktop \
    && mkdir /workspace && chown desktop:desktop /workspace
RUN apt-get update && apt-get install -y --no-install-recommends fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*
COPY desktop_agent.py /opt/hive/desktop_agent.py
COPY entrypoint.sh /opt/hive/entrypoint.sh
RUN chmod 755 /opt/hive/entrypoint.sh
USER 10001:10001
WORKDIR /workspace
ENV DISPLAY=:99 HOME=/home/desktop PYTHONDONTWRITEBYTECODE=1
EXPOSE 5900 5901 8765
ENTRYPOINT ["/opt/hive/entrypoint.sh"]
