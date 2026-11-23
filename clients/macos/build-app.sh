#!/bin/sh
# Build with Xcode Command Line Tools on macOS. Optionally set SIGNING_IDENTITY.
set -eu
src=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
bundle=${1:-"$src/../../data/macos-build/Transtehcom KPI.app"}
mkdir -p "$bundle/Contents/MacOS" "$bundle/Contents/Resources"
cp "$src/Info.plist" "$bundle/Contents/Info.plist"
cp "$src/Transtehcom.icns" "$bundle/Contents/Resources/Transtehcom.icns"
xcrun --sdk macosx clang -arch arm64 -arch x86_64 -mmacosx-version-min=12.0 \
    -Os -fobjc-arc -fblocks -framework Cocoa -framework WebKit \
    "$src/Dashboard.m" -o "$bundle/Contents/MacOS/TranstehcomKPI"
codesign --force --sign "${SIGNING_IDENTITY:--}" "$bundle"
codesign --verify --all-architectures --strict "$bundle"
lipo -verify_arch arm64 x86_64 "$bundle/Contents/MacOS/TranstehcomKPI"
