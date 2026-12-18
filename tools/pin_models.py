"""Write src/pdfrag/models.json: every model file pinned to a commit and a SHA-256.

Developer tool. The app reads the result and never asks Hugging Face what is current.
"""
import json
import pathlib
import urllib.request

# id -> (role, repo, licence, files)
WANT = {
    "qwen3.5-9b-q4": ("chat", "unsloth/Qwen3.5-9B-GGUF", "apache-2.0", ["Qwen3.5-9B-Q4_K_M.gguf", "mmproj-F16.gguf"]),
    "gemma-4-12b-qat": ("chat", "google/gemma-4-12B-it-qat-q4_0-gguf", "apache-2.0",
                        ["gemma-4-12b-it-qat-q4_0.gguf", "mmproj-gemma-4-12b-it-qat-q4_0.gguf"]),
    "embeddinggemma-2": ("embed", "ggml-org/embeddinggemma-2-GGUF", "apache-2.0",
                         ["embeddinggemma-2-Q8_0.gguf", "mmproj-embeddinggemma-2-Q8_0.gguf"]),
    "qwen3-reranker-0.6b": ("rerank", "ggml-org/Qwen3-Reranker-0.6B-Q8_0-GGUF", "apache-2.0",
                            ["qwen3-reranker-0.6b-q8_0.gguf"]),
    "minicpm-ocr-1": ("ocr", "openbmb/MiniCPM-OCR-1.0-gguf", "apache-2.0",
                      ["MiniCPM-OCR-1_0-Q8_0.gguf", "mmproj-model-f16-4x.gguf"]),
    "glm-ocr": ("ocr", "ggml-org/GLM-OCR-GGUF", "mit", ["GLM-OCR-Q8_0.gguf", "mmproj-GLM-OCR-Q8_0.gguf"]),
}


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "model-pin"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


out = {}
for mid, (role, repo, lic, files) in WANT.items():
    rev = get(f"https://huggingface.co/api/models/{repo}")["sha"]
    tree = {f["path"]: f for f in get(f"https://huggingface.co/api/models/{repo}/tree/{rev}?recursive=true")}
    out[mid] = {"role": role, "repo": repo, "revision": rev, "license": lic,
                "files": [{"name": n, "size": tree[n]["size"], "sha256": tree[n]["lfs"]["oid"]} for n in files]}
    print(f"{mid:22} {rev[:10]} {sum(f['size'] for f in out[mid]['files']) / 2**30:.2f} GiB")
dest = pathlib.Path(__file__).parents[1] / "src/pdfrag/models.json"
dest.write_text(json.dumps(out, indent=1) + "\n")
