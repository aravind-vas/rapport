#!/bin/zsh
# Make ~/Applications/Rapport.app: a double-clickable launcher that runs this folder's start.sh in Terminal.
# If Rapport is already running it only opens the page. It also answers rapport:// links, with the same effect.
# Run it again if you move this folder. Remove it by deleting the app.
set -e
REPO="${0:A:h:h}"
APP="${1:-$HOME/Applications/Rapport.app}"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$REPO/desktop/app/src-tauri/icons/icon.icns" "$APP/Contents/Resources/icon.icns"

cat > "$APP/Contents/Info.plist" <<'PL'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>Rapport</string>
  <key>CFBundleDisplayName</key><string>Rapport</string>
  <key>CFBundleIdentifier</key><string>local.rapport-launcher</string>
  <key>CFBundleExecutable</key><string>Rapport</string>
  <key>CFBundleIconFile</key><string>icon</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSUIElement</key><true/>
  <key>LSArchitecturePriority</key><array><string>arm64</string></array>
  <key>LSRequiresNativeExecution</key><true/>
  <key>CFBundleURLTypes</key><array><dict>
    <key>CFBundleURLName</key><string>Start Rapport</string>
    <key>CFBundleURLSchemes</key><array><string>rapport</string></array>
  </dict></array>
</dict></plist>
PL

cat > "$APP/Contents/MacOS/Rapport" <<'SH'
#!/bin/zsh
URL="http://127.0.0.1:8765"
if /usr/bin/curl -s -o /dev/null --max-time 3 "$URL/"; then
  exec /usr/bin/open "$URL"
fi
exec /usr/bin/open -a Terminal "${0:A:h:h}/Resources/Start Rapport.command"
SH

{
  print '#!/bin/zsh'
  print -r -- "START=${(qq)REPO}/start.sh"
  cat <<'SH'
clear
print "Starting Rapport. Your browser will open in a few seconds."
print "Plug the DJI transmitter in by USB-C to import its recordings."
print "When you are done, press Ctrl-C here (or close this window).\n"
if [[ ! -x "$START" ]]; then
  print "Could not find $START - was the rapport folder moved?"; exit 1
fi
exec "$START"
SH
} > "$APP/Contents/Resources/Start Rapport.command"
chmod 755 "$APP/Contents/MacOS/Rapport" "$APP/Contents/Resources/Start Rapport.command"
print "Made $APP"
