#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
if ! /usr/bin/xcode-select -p >/dev/null 2>&1; then
    echo "Для сборки нужны Apple Command Line Tools. После установки откройте этот файл ещё раз."
    /usr/bin/xcode-select --install
    exit 1
fi
assets=goat.zip
[[ -f "$assets" ]] || assets=../build/goat.zip
app="$HOME/Applications/TTK Fire Goat.app"
stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
bundle="$stage/TTK Fire Goat.app"
mkdir -p "$bundle/Contents/"{MacOS,Resources}
/usr/bin/ditto -x -k "$assets" "$bundle/Contents/Resources"
scene=scene
[[ -d "$scene" ]] || scene=../scene
/usr/bin/xcrun clang -fobjc-arc -O2 -arch x86_64 -arch arm64 -mmacosx-version-min=11.0 \
    -I"$scene" -framework AppKit -framework ApplicationServices -framework Carbon \
    Goat.m "$scene/goat.c" "$scene/draw.c" -o "$bundle/Contents/MacOS/TTKGoat"
cp Info.plist "$bundle/Contents/"
/usr/bin/codesign --force --sign - "$bundle"
mkdir -p "$HOME/Applications"
/usr/bin/ditto "$bundle" "$app"
/usr/bin/open "$app"
