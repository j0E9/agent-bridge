#!/bin/bash
# Makes agent-bridge-macos.dmg: open it and drag Agent Bridge to Applications.
set -e
cd "$(dirname "$0")/.."
version=$(tr -d '[:space:]' < VERSION)
pyinstaller --noconfirm --windowed --name "Agent Bridge" --icon assets/icon.png \
  --osx-bundle-identifier io.github.j0e9.agentbridge --add-data "ui.html:." --add-data "VERSION:." --add-data "skills:skills" bridge.py
plist="dist/Agent Bridge.app/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleShortVersionString $version" "$plist"
codesign --force --deep --sign - "dist/Agent Bridge.app"  # the changed file broke the seal
mkdir -p dist/dmg
mv "dist/Agent Bridge.app" dist/dmg/
ln -s /Applications dist/dmg/Applications
hdiutil create -volname "Agent Bridge" -srcfolder dist/dmg -ov -format UDZO agent-bridge-macos.dmg
