#!/bin/zsh
# Open Rapport by itself when a DJI mic is plugged in by USB. Turn it off with: scripts/install_autostart.sh --remove
#
# macOS runs a short check each time any drive is mounted; nothing stays running in between. The check asks macOS for
# each drive's hardware name ("Mic Tx" on a DJI transmitter), so the name shown in Finder does not matter and no
# drive is opened. It lives inside Rapport.app because background jobs may not read scripts kept in ~/Documents.
set -e
LABEL="local.rapport-autostart"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
APP="$HOME/Applications/Rapport.app"
CHECK="$APP/Contents/Resources/on-mount"

if [[ "$1" == "--remove" ]]; then
  launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
  rm -f "$PLIST"
  print "Rapport no longer opens when the mic is plugged in."; exit 0
fi

"${0:A:h}/install_launcher.sh" "$APP"
cat > "$CHECK" <<'SH'
#!/bin/zsh
running() { /usr/bin/curl -s -o /dev/null --max-time 2 http://127.0.0.1:8765/; }
for drive in /Volumes/*(N/); do
  media="$(/usr/sbin/diskutil info -plist "$drive" 2>/dev/null | /usr/bin/plutil -extract MediaName raw -o - - 2>/dev/null)" || continue
  [[ "${media:l}" == *mic* && "${media:l}" == *tx* ]] || continue
  running && exit 0                       # it is open already and will import by itself
  /usr/bin/open "${0:A:h:h:h}"
  # Stay until Rapport answers: a case with two transmitters mounts two drives, and must open it only once.
  for i in {1..60}; do running && exit 0; /bin/sleep 2; done
  exit 0
done
SH
chmod 755 "$CHECK"

mkdir -p "$HOME/Library/LaunchAgents"
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>/bin/zsh</string><string>$CHECK</string></array>
  <key>StartOnMount</key><true/>
  <key>AssociatedBundleIdentifiers</key><string>local.rapport-launcher</string>
</dict></plist>
PL
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
print "Rapport will open when the DJI mic is plugged in by USB."
