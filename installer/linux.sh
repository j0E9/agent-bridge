#!/bin/bash
# Makes agent-bridge-linux.deb from the built agent-bridge-linux.
set -e
cd "$(dirname "$0")/.."
root=dist/deb
mkdir -p $root/DEBIAN $root/usr/bin $root/usr/share/applications $root/usr/share/icons/hicolor/256x256/apps
install -m 755 agent-bridge-linux $root/usr/bin/agent-bridge
install -m 644 assets/icon.png $root/usr/share/icons/hicolor/256x256/apps/agent-bridge.png
cat > $root/usr/share/applications/agent-bridge.desktop <<'D'
[Desktop Entry]
Type=Application
Name=Agent Bridge
Comment=A team of AIs working together
Exec=/usr/bin/agent-bridge
Icon=agent-bridge
Terminal=true
Categories=Development;
D
cat > $root/DEBIAN/control <<D
Package: agent-bridge
Version: $(tr -d '[:space:]' < VERSION)
Architecture: amd64
Maintainer: Agent Bridge <noreply@github.com>
Homepage: https://github.com/j0E9/agent-bridge
Depends: curl | wget, ca-certificates, bash
Description: A team of AIs working together
 One chat per project for Claude Code, Codex and other AIs.
D
dpkg-deb --build --root-owner-group $root agent-bridge-linux.deb
