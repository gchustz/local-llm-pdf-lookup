#!/bin/sh
# Builds the Mac app (Apple silicon, Metal llama.cpp) and a disk image to install it from:
#   packaging/build_mac.sh LLAMA_FOLDER OUTDIR
# Optional: MAC_SIGN_IDENTITY="Developer ID Application: ..." (defaults to ad-hoc "-").
set -eu
cd "$(dirname "$0")/.."
[ $# -eq 2 ] || { echo "usage: packaging/build_mac.sh LLAMA_FOLDER OUTDIR" >&2; exit 2; }
[ "$(uname -m)" = "arm64" ] || { echo "Apple silicon (arm64) is required for the Mac build" >&2; exit 1; }
LLAMA=$1
if [ ! -x "$LLAMA/llama-server" ]; then
  found=$(find "$LLAMA" -maxdepth 2 -name llama-server -type f 2>/dev/null | head -1)
  [ -n "$found" ] || { echo "llama-server not found under $LLAMA" >&2; exit 1; }
  LLAMA=$(dirname "$found")
fi
export LLAMA
out=$2
sign=${MAC_SIGN_IDENTITY:--}
mkdir -p "$out"
uv run pyinstaller --noconfirm --distpath "$out/dist" --workpath "$out/work" packaging/pdfrag.spec > "$out/build.log" 2>&1 || { tail -20 "$out/build.log"; exit 1; }
app="$out/dist/PDF Library.app"
# PyInstaller rewrites where programs look for their libraries, and then llama-server doesn't find its own. Its files go back in as they were.
for f in "$app/Contents/Frameworks/llama"/*; do
  if [ -f "$f" ] && [ ! -L "$f" ]; then rm "$f"; cp "$LLAMA/$(basename "$f")" "$f"; fi
done
if [ "$sign" = "-" ]; then
  codesign --force --deep --sign - "$app" 2>> "$out/build.log"
else
  codesign --force --deep --options runtime --timestamp --sign "$sign" "$app" 2>> "$out/build.log"
fi
for bin in "$app/Contents/MacOS/PDF Library" "$app/Contents/Frameworks/llama/llama-server"; do
  arch=$(lipo -archs "$bin")
  [ "$arch" = "arm64" ] || { echo "expected arm64 for $bin, got $arch" >&2; exit 1; }
done
"$app/Contents/Frameworks/llama/llama-server" --version > "$out/server.log" 2>&1 || { echo "the packaged llama-server does not start:"; tail -5 "$out/server.log"; exit 1; }
"$app/Contents/Frameworks/llama/llama-server" --list-devices > "$out/devices.log" 2>&1 || { echo "llama-server --list-devices failed:"; tail -5 "$out/devices.log"; exit 1; }
grep -q "MTL" "$out/devices.log" || { echo "Metal device not found by packaged llama-server:"; cat "$out/devices.log"; exit 1; }
codesign --verify --deep --strict "$app" && echo "signature: $(codesign -dv "$app" 2>&1 | grep -E '^(Signature|Authority)' | head -1 || echo 'see codesign -dv')"
rm -rf "$out/image" "$out/PDF-Library.dmg"
mkdir "$out/image"
cp -Rc "$app" "$out/image/"
ln -s /Applications "$out/image/Applications"
hdiutil create -quiet -volname "PDF Library" -srcfolder "$out/image" -fs APFS -format ULFO "$out/PDF-Library.dmg"
hdiutil verify "$out/PDF-Library.dmg" >> "$out/build.log" 2>&1
rm -rf "$out/image"
du -sh "$app" "$out/PDF-Library.dmg"
