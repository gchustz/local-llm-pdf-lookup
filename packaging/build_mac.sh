#!/bin/sh
# Builds the Mac app and a disk image to install it from:  packaging/build_mac.sh LLAMA_FOLDER OUTDIR
# Use the local scheduling wrapper on shared CI hosts.
set -e
cd "$(dirname "$0")/.."
export LLAMA=$1
out=$2
mkdir -p "$out"
uv run pyinstaller --noconfirm --distpath "$out/dist" --workpath "$out/work" packaging/pdfrag.spec > "$out/build.log" 2>&1 || { tail -5 "$out/build.log"; exit 1; }
app="$out/dist/PDF Library.app"
# PyInstaller rewrites where programs look for their libraries, and then llama-server doesn't find its own. Its files go back in as they were.
for f in "$app/Contents/Frameworks/llama"/*; do
  if [ -f "$f" ] && [ ! -L "$f" ]; then rm "$f"; cp "$LLAMA/$(basename "$f")" "$f"; fi
done
codesign --force --deep --sign - "$app" 2>> "$out/build.log"
"$app/Contents/Frameworks/llama/llama-server" --version > "$out/server.log" 2>&1 || { echo "the packaged llama-server does not start:"; tail -3 "$out/server.log"; exit 1; }
codesign --verify --deep --strict "$app" && echo "signature: $(codesign -dv "$app" 2>&1 | grep -E '^Signature' || echo 'see codesign -dv')"
rm -rf "$out/image" "$out/PDF-Library.dmg"
mkdir "$out/image"
cp -Rc "$app" "$out/image/"
ln -s /Applications "$out/image/Applications"
hdiutil create -quiet -volname "PDF Library" -srcfolder "$out/image" -fs APFS -format ULFO "$out/PDF-Library.dmg"
rm -rf "$out/image"
du -sh "$app" "$out/PDF-Library.dmg"
