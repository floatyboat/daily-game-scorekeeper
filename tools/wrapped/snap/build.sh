#!/bin/sh
# Builds snap, the HTML-to-PNG tool cards.py runs, into reports/wrapped/bin.
# Some Command Line Tools installs carry a stale module map that defines
# SwiftBridging a second time, which breaks any build; an overlay hides it from
# this one build, and nothing under /Library is touched.
set -e
cd "$(dirname "$0")"
BIN="$(cd ../../.. && pwd)/reports/wrapped/bin"
mkdir -p "$BIN"
: > "$BIN/empty.modulemap"
cat > "$BIN/overlay.yaml" <<YAML
{"version": 0, "case-sensitive": "false", "roots": [
  {"name": "/Library/Developer/CommandLineTools/usr/include/swift", "type": "directory",
   "contents": [{"name": "module.modulemap", "type": "file",
                 "external-contents": "$BIN/empty.modulemap"}]}]}
YAML
swiftc -O snap.swift -o "$BIN/snap" -module-cache-path "$BIN/cache" \
  -vfsoverlay "$BIN/overlay.yaml" -Xcc -ivfsoverlay -Xcc "$BIN/overlay.yaml"
rm -rf "$BIN/cache"
