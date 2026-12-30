#!/bin/sh
# Copyright (C) 2026 raba
# SPDX-License-Identifier: GPL-3.0-or-later
# Installs Puckpilot for the current user; no root needed. "./install.sh remove" undoes it.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
app="${XDG_DATA_HOME:-$HOME/.local/share}/puckpilot"
conf="${XDG_CONFIG_HOME:-$HOME/.config}/puckpilot"
units="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"

if [ "${1:-}" = remove ]; then
    systemctl --user disable --now puckpilot.service || true
    rm -f "$units/puckpilot.service" "$app/puckpilot.py" "$app/config.toml"
    rmdir "$app" 2>/dev/null || true
    systemctl --user daemon-reload
    echo "Removed. Your settings are still in $conf"
    exit 0
fi

python3 -c 'import evdev, dbus, gi' || { echo "Install python-evdev, python-dbus and python-gobject first."; exit 1; }
[ -w /dev/uinput ] || { echo "No write access to /dev/uinput (are you in the input group?)"; exit 1; }
mkdir -p "$app" "$conf" "$units"
cp "$here/puckpilot.py" "$here/config.toml" "$app/"
[ -e "$conf/config.toml" ] || cp "$here/config.toml" "$conf/config.toml"
cat > "$units/puckpilot.service" <<EOF
[Unit]
Description=Puckpilot: SpaceMouse for ordinary apps
PartOf=graphical-session.target
After=graphical-session.target

[Service]
ExecStart=/usr/bin/python3 "$app/puckpilot.py"
Restart=on-failure
RestartSec=3

[Install]
WantedBy=graphical-session.target
EOF
systemctl --user daemon-reload
systemctl --user enable puckpilot.service
systemctl --user restart puckpilot.service
echo "Running. Settings: $conf/config.toml"
