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
if [[ "${1:-}" == "--release" ]]; then
    : "${SIGNING_IDENTITY:?Укажите Developer ID Application в SIGNING_IDENTITY}"
    : "${NOTARY_PROFILE:?Укажите профиль связки ключей в NOTARY_PROFILE}"
    /usr/bin/codesign --force --options runtime --timestamp --sign "$SIGNING_IDENTITY" "$bundle"
    /usr/bin/codesign --verify --strict "$bundle"
    /usr/bin/ditto -c -k --keepParent "$bundle" "$stage/submission.zip"
    /usr/bin/xcrun notarytool submit "$stage/submission.zip" --keychain-profile "$NOTARY_PROFILE" --wait
    /usr/bin/xcrun stapler staple "$bundle"
    /usr/bin/xcrun stapler validate "$bundle"
    /usr/sbin/spctl --assess --type execute "$bundle"
    /usr/bin/ditto -c -k --keepParent "$bundle" "$stage/release.zip"
    /bin/mv "$stage/release.zip" "TTK-Goat-1.0-macOS.zip"
    exit 0
fi
/usr/bin/codesign --force --sign - "$bundle"
mkdir -p "$HOME/Applications"
/usr/bin/ditto "$bundle" "$app"
/usr/bin/open "$app"
