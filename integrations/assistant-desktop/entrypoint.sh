#!/bin/sh
set -eu
mkdir -p "$HOME/.config" /tmp/runtime-desktop
chmod 700 /tmp/runtime-desktop
export XDG_RUNTIME_DIR=/tmp/runtime-desktop
Xvfb :99 -screen 0 1280x800x24 -nolisten tcp -noreset &
for n in 1 2 3 4 5 6 7 8 9 10; do
  [ -S /tmp/.X11-unix/X99 ] && break
  sleep .2
done
openbox >/tmp/openbox.log 2>&1 &
x11vnc -display :99 -rfbport 5900 -listen 0.0.0.0 -forever -shared -nopw -noxdamage -quiet >/tmp/vnc-control.log 2>&1 &
x11vnc -display :99 -rfbport 5901 -listen 0.0.0.0 -forever -shared -nopw -viewonly -noxdamage -quiet >/tmp/vnc-view.log 2>&1 &
xterm -title 'Assistant isolated terminal' -geometry 90x16+10+510 >/tmp/xterm.log 2>&1 &
exec python3 /opt/hive/desktop_agent.py
