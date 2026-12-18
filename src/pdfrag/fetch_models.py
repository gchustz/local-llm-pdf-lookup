"""The one step that uses the network: download pinned model files and check their hashes.

Run on request only (`python -m pdfrag.fetch_models --dir DIR [MODEL ...]`). The app itself never imports this.
Downloads resume, and a file gets its final name only after its SHA-256 matches.
"""
import argparse
import hashlib
import json
import pathlib
import sys
import time
import urllib.error
import urllib.request

MANIFEST = pathlib.Path(__file__).with_name("models.json")
CHUNK = 1 << 20


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(CHUNK):
            h.update(block)
    return h.hexdigest()


def fetch(url, part, size):
    have = part.stat().st_size if part.exists() else 0
    if have > size:
        part.unlink()
        have = 0
    if have == size:
        return
    req = urllib.request.Request(url, headers={"User-Agent": "model-fetch", "Range": f"bytes={have}-"})
    with urllib.request.urlopen(req, timeout=60) as r, open(part, "ab" if r.status == 206 else "wb") as f:
        while block := r.read(CHUNK):
            f.write(block)


def ensure(model_id, spec, root, tries=6):
    folder = root / model_id
    folder.mkdir(parents=True, exist_ok=True)
    for item in spec["files"]:
        final = folder / item["name"]
        if final.exists() and final.stat().st_size == item["size"]:
            print(f"have  {model_id}/{item['name']}", flush=True)
            continue
        part = final.with_name(final.name + ".part")
        url = f"https://huggingface.co/{spec['repo']}/resolve/{spec['revision']}/{item['name']}"
        for attempt in range(1, tries + 1):
            try:
                fetch(url, part, item["size"])
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
                print(f"retry {item['name']} ({attempt}/{tries}): {e}", flush=True)
                time.sleep(min(60, 2 ** attempt))
                continue
            if part.stat().st_size < item["size"]:
                continue
            if sha256(part) == item["sha256"]:
                part.rename(final)
                print(f"ok    {model_id}/{item['name']} {item['size'] / 2**30:.2f} GiB", flush=True)
                break
            print(f"hash mismatch, starting over: {item['name']}", flush=True)
            part.unlink()
        else:
            raise SystemExit(f"could not download {model_id}/{item['name']}")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--dir", required=True, type=pathlib.Path)
    p.add_argument("models", nargs="*", help="model ids (default: all)")
    a = p.parse_args(argv)
    manifest = json.loads(MANIFEST.read_text())
    unknown = set(a.models) - set(manifest)
    if unknown:
        p.error(f"unknown models: {', '.join(sorted(unknown))}")
    for model_id in a.models or manifest:
        ensure(model_id, manifest[model_id], a.dir)


if __name__ == "__main__":
    sys.exit(main())
