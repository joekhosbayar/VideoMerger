#!/bin/bash
# Builds build/VideoMerger.app, a self-contained Apple silicon app with its own Python and ffmpeg.
# Needs Xcode and uv (https://docs.astral.sh/uv/). Pass --install to also copy it to /Applications.
set -euo pipefail
cd "$(dirname "$0")/.."
PYTHON_VERSION=3.12
FFMPEG_PACKAGE="imageio-ffmpeg==0.6.0"

swift build -c release --arch arm64 --product VideoMergerApp
BIN="$(swift build -c release --arch arm64 --show-bin-path)"

APP="build/VideoMerger.app"
ENGINE="$APP/Contents/Resources/engine"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$ENGINE/app"
cp "$BIN/VideoMergerApp" "$APP/Contents/MacOS/VideoMerger"

# A relocatable Python, kept in build/runtime between builds.
uv python install --no-bin --install-dir build/runtime "cpython-$PYTHON_VERSION-macos-aarch64-none"
RUNTIME="$(find "$PWD/build/runtime" -maxdepth 1 -type d -name "cpython-$PYTHON_VERSION.*-macos-aarch64-none" | sort -V | tail -1)"
cp -R "$RUNTIME" "$ENGINE/python"
uv pip install --quiet --python "$ENGINE/python/bin/python3" --break-system-packages "$FFMPEG_PACKAGE"

# Leave out what the engine never uses.
LIB="$ENGINE/python/lib/python$PYTHON_VERSION"
rm -rf "$ENGINE/python/"{include,share} "$ENGINE/python/lib/"{tcl*,tk*,itcl*,thread*,pkgconfig} \
       "$LIB/"{test,idlelib,tkinter,turtledemo,ensurepip,lib2to3,pydoc_data} "$LIB/site-packages/"pip* "$LIB/config-"*
find "$ENGINE/python/bin" -type f ! -name "python$PYTHON_VERSION" -delete
find "$ENGINE/python/bin" -type l ! -name "python3" -delete

cp ../{engine,importer,probe,merge,joins,core}.py "$ENGINE/app/"
# Compile now: the app must not write inside its own signed bundle.
"$ENGINE/python/bin/python3" -m compileall -q --invalidation-mode unchecked-hash "$ENGINE/app" "$LIB" >/dev/null || true

swift scripts/icon.swift build/icon.iconset
iconutil -c icns build/icon.iconset -o "$APP/Contents/Resources/AppIcon.icns"

# YouTube uploads need a Google "iOS" OAuth client ID. It isn't secret, but belongs to whoever builds the app.
CLIENT_ID=""
if [ -f google-client-id.txt ]; then CLIENT_ID="$(tr -d '[:space:]' < google-client-id.txt)"; fi
if [ -z "$CLIENT_ID" ]; then
  echo "No mac/google-client-id.txt, so this build has no YouTube uploads. See the README."
elif ! [[ "$CLIENT_ID" =~ ^[0-9]+-[a-z0-9]+\.apps\.googleusercontent\.com$ ]]; then
  echo "mac/google-client-id.txt does not hold a Google client ID." >&2; exit 1
fi

cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>VideoMerger</string>
  <key>CFBundleDisplayName</key><string>VideoMerger</string>
  <key>CFBundleIdentifier</key><string>com.joekhosbayar.videomerger</string>
  <key>CFBundleExecutable</key><string>VideoMerger</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>1.0.0</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSMinimumSystemVersion</key><string>14.0</string>
  <key>LSApplicationCategoryType</key><string>public.app-category.video</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>GoogleClientID</key><string>$CLIENT_ID</string>
  <key>NSRemovableVolumesUsageDescription</key><string>VideoMerger reads clips from camera cards and saves finished videos to your drive.</string>
  <key>NSDesktopFolderUsageDescription</key><string>VideoMerger reads the clips in folders you choose.</string>
  <key>NSDocumentsFolderUsageDescription</key><string>VideoMerger reads the clips in folders you choose.</string>
  <key>NSDownloadsFolderUsageDescription</key><string>VideoMerger reads the clips in folders you choose.</string>
  <key>CFBundleDocumentTypes</key>
  <array>
    <dict>
      <key>CFBundleTypeName</key><string>Folder</string>
      <key>CFBundleTypeRole</key><string>Viewer</string>
      <key>LSHandlerRank</key><string>None</string>
      <key>LSItemContentTypes</key><array><string>public.folder</string><string>public.volume</string></array>
    </dict>
  </array>
</dict>
</plist>
PLIST

find "$ENGINE" -type f \( -name "*.so" -o -name "*.dylib" -o -name "ffmpeg-*" -o -name "python$PYTHON_VERSION" \) \
  -exec codesign --force --sign - {} + 2>/dev/null
codesign --force --sign - "$APP" 2>/dev/null
codesign --verify --strict "$APP"
echo "Built $PWD/$APP ($(du -sh "$APP" | cut -f1))"

if [ "${1:-}" = "--install" ]; then
  rm -rf "/Applications/VideoMerger.app"
  cp -R "$APP" /Applications/
  echo "Installed /Applications/VideoMerger.app"
fi
