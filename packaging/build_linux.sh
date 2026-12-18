#!/bin/sh
# Builds the Linux x86_64 bundle and tarball with bundled CUDA and Vulkan llama.cpp servers:
#   packaging/build_linux.sh CUDA_FOLDER VULKAN_FOLDER OUTDIR
# The app selects CUDA at start when a compatible NVIDIA driver and card are present, else Vulkan, never CPU.
set -eu
cd "$(dirname "$0")/.."
[ $# -eq 3 ] || { echo "usage: packaging/build_linux.sh CUDA_FOLDER VULKAN_FOLDER OUTDIR" >&2; exit 2; }
[ "$(uname -m)" = "x86_64" ] || { echo "Linux x86_64 is required for this build" >&2; exit 1; }

resolve_llama() {
  dir=$1
  if [ ! -x "$dir/llama-server" ]; then
    found=$(find "$dir" -maxdepth 2 -name llama-server -type f 2>/dev/null | head -1)
    [ -n "$found" ] || { echo "llama-server not found under $dir" >&2; exit 1; }
    dir=$(dirname "$found")
  fi
  printf '%s\n' "$dir"
}

LLAMA_CUDA=$(resolve_llama "$1")
LLAMA_VULKAN=$(resolve_llama "$2")
export LLAMA_CUDA LLAMA_VULKAN
out=$3
mkdir -p "$out"

uv run pyinstaller --noconfirm --distpath "$out/dist" --workpath "$out/work" packaging/pdfrag.spec > "$out/build.log" 2>&1 || { tail -25 "$out/build.log"; exit 1; }

app="$out/dist/PDF Library"

# Keep original llama.cpp shared libraries and symlinks intact per backend so CUDA and Vulkan never collide.
restore_backend() {
  src=$1 dst=$2
  rm -rf "$dst"
  mkdir -p "$dst"
  for f in "$src"/*; do
    base=$(basename "$f")
    case "$base" in
      llama-server|*LICENSE*|*license*|libllama-server-impl*.so*) cp -a "$f" "$dst/" ;;
      *.so|*.so.*)
        case "$base" in
          *-impl*) ;;
          *) cp -a "$f" "$dst/" ;;
        esac
        ;;
    esac
  done
}

restore_backend "$LLAMA_CUDA" "$app/_internal/llama/cuda"
restore_backend "$LLAMA_VULKAN" "$app/_internal/llama/vulkan"

for sub in cuda vulkan; do
  srv="$app/_internal/llama/$sub/llama-server"
  file "$srv" | grep -q "x86-64" || { echo "expected x86-64 for $srv" >&2; exit 1; }
  if [ "$sub" = "cuda" ] && ldd "$srv" 2>/dev/null | grep -q "libcuda\.so\.1 => not found"; then
    other_missing=$(ldd "$srv" 2>/dev/null | grep "not found" | grep -v "libcuda\.so\.1" || true)
    [ -z "$other_missing" ] || { echo "missing libraries for $srv:" >&2; echo "$other_missing" >&2; exit 1; }
    echo "note: libcuda.so.1 not installed on this build host; verified all other shared libraries resolve for cuda llama-server"
  else
    "$srv" --version > "$out/server-$sub.log" 2>&1 || { echo "packaged $sub llama-server does not start:"; tail -5 "$out/server-$sub.log"; exit 1; }
  fi
done
file "$app/PDF Library" | grep -q "x86-64" || { echo "expected x86-64 for PDF Library" >&2; exit 1; }

tarball="$out/PDF-Library-linux-x86_64.tar.gz"
rm -f "$tarball"
tar -czf "$tarball" -C "$out/dist" "PDF Library"
tar -tzf "$tarball" > /dev/null
du -sh "$app" "$tarball"
sha256sum "$tarball"
