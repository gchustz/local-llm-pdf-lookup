"""Collects the licences of everything that is inside the built app into one text file. Called by pdfrag.spec."""
import importlib.metadata as md
import json
import pathlib


def write(target, modules, llama, models, used_models):
    """modules: names of the Python modules that PyInstaller took along. Returns the packages without a licence text."""
    owners = md.packages_distributions()
    names = sorted({d for m in modules for d in owners.get(m.split(".")[0], [])}, key=str.casefold)
    parts, bare = [], []
    for name in names:
        dist = md.distribution(name)
        if name.casefold() in ("pdfrag", "pdf-rag"):
            continue
        meta = dist.metadata
        kind = meta.get("License-Expression") or next((c.rpartition(" :: ")[2] for c in meta.get_all("Classifier", []) if c.startswith("License ::")), "") or (meta.get("License") or "").split("\n")[0][:80]
        texts = [pathlib.Path(dist.locate_file(f)) for f in dist.files or [] if f.suffix not in (".py", ".pyc") and (
            any(w in f.name.upper() for w in ("LICENSE", "LICENCE", "COPYING", "NOTICE")) or any(w in str(f.parent).lower() for w in ("licenses", "licences")))]
        body = "\n\n".join(t.read_text(encoding="utf-8", errors="replace").strip() for t in texts if t.is_file())
        if not body:
            bare.append(f"{name} ({kind or 'licence not stated'})")
        parts.append(f"{'=' * 100}\n{name} {dist.version}   {kind}\n{meta.get('Home-page') or ''}\n\n{body}")
    llama_dirs = [pathlib.Path(p) for p in (llama if isinstance(llama, (list, tuple)) else [llama])]
    seen_llama = set()
    for folder in llama_dirs:
        for f in sorted(folder.iterdir()):
            if "LICENSE" in f.name.upper() and f.name not in seen_llama:
                seen_llama.add(f.name)
                parts.append(f"{'=' * 100}\nllama.cpp: {f.name}\n\n{f.read_text(encoding='utf-8', errors='replace').strip()}")
    used = "\n".join(f"- {m['title'] if 'title' in m else k}: {m.get('licence') or m.get('license') or 'see the model page'}, https://huggingface.co/{m.get('repo', '')}"
                     for k, m in json.loads(pathlib.Path(models).read_text(encoding="utf-8")).items() if k in used_models)
    head = ("PDF Library contains the following software of other people. Their licences are printed below.\n\n"
            f"The language models are downloaded separately and have their own licences:\n{used}\n\n")
    pathlib.Path(target).write_text(head + "\n\n".join(parts) + "\n", encoding="utf-8")
    return bare
