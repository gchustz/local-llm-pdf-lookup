"""Find and download the distractor PDFs listed in distractors.toml.

  uv run python -I corpus/distractors.py find                 searches -> distractors.json (a fixed list of files)
  uv run python -I corpus/distractors.py get DEST [DOMAIN...]   download, check, count pages, write PROVENANCE.md
"""
import concurrent.futures as cf
import datetime
import hashlib
import json
import pathlib
import re
import sys
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))
LIST = HERE / "distractors.json"
MAX_BYTES = 120 * 2**20
AGENT = {"User-Agent": "pdf-corpus-fetch/1.0"}


def fetch(url, timeout=90):
    for wait in (3, 15, 40, None):
        try:
            return urllib.request.urlopen(urllib.request.Request(url, headers=AGENT), timeout=timeout)
        except urllib.error.HTTPError as e:
            if wait is None or e.code not in (429, 500, 502, 503, 504):
                raise
        except (urllib.error.URLError, TimeoutError):
            if wait is None:
                raise
        time.sleep(wait)


def ntrs(search, each):
    q = urllib.parse.urlencode({"q": search, "page.size": 60})
    n = 0
    for r in json.load(fetch(f"https://ntrs.nasa.gov/api/citations/search?{q}"))["results"]:
        right = (r.get("copyright") or {}).get("determinationType", "")
        files = [d for d in r.get("downloads", []) if d.get("mimetype") == "application/pdf"]
        if right == "GOV_PUBLIC_USE_PERMITTED" and files and n < each:
            n += 1
            yield {"title": r["title"], "url": "https://ntrs.nasa.gov" + files[0]["links"]["original"],
                   "licence": "US government work, public use permitted (NTRS record)", "page": f"https://ntrs.nasa.gov/citations/{r['id']}"}


def arxiv(subset, each):
    start = (datetime.date.today() - datetime.timedelta(days=40)).isoformat()
    until = (datetime.date.today() - datetime.timedelta(days=33)).isoformat()
    q = urllib.parse.urlencode({"verb": "ListRecords", "metadataPrefix": "arXiv", "set": subset, "from": start, "until": until})
    ns = "{http://arxiv.org/OAI/arXiv/}"
    n = 0
    for r in ET.parse(fetch(f"https://oaipmh.arxiv.org/oai?{q}", 180)).iter(f"{ns}arXiv"):
        if "creativecommons.org/licenses/by/4.0" in (r.findtext(f"{ns}license") or "") and n < each:
            n += 1
            aid = r.findtext(f"{ns}id")
            yield {"title": " ".join(r.findtext(f"{ns}title").split()), "url": f"https://arxiv.org/pdf/{aid}", "licence": "CC BY 4.0",
                   "page": f"https://arxiv.org/abs/{aid}"}


def archive(search, each):
    q = urllib.parse.urlencode({"q": f"mediatype:(texts) AND date:[1860-01-01 TO 1928-12-31] AND format:(Text PDF) AND NOT access-restricted-item:(true) AND {search}",
                                "fl[]": "identifier", "rows": 40, "sort[]": "downloads desc", "output": "json"})
    n = 0
    for d in json.load(fetch(f"https://archive.org/advancedsearch.php?{q}"))["response"]["docs"]:
        if n >= each:
            return
        meta = json.load(fetch(f"https://archive.org/metadata/{d['identifier']}"))
        files = [f for f in meta.get("files", []) if f.get("format") == "Text PDF" and f.get("private") != "true"]
        year = re.search(r"1[89]\d\d", str(meta["metadata"].get("date", "")))
        if not files or not year or int(year[0]) > 1928 or int(files[0]["size"]) > MAX_BYTES:
            continue
        n += 1
        title = meta["metadata"]["title"]
        yield {"title": title if isinstance(title, str) else title[0], "page": f"https://archive.org/details/{d['identifier']}",
               "url": f"https://archive.org/download/{d['identifier']}/{urllib.parse.quote(files[0]['name'])}",
               "licence": f"Public domain in the US (printed {year[0]})"}


def find():
    spec = tomllib.loads((HERE / "distractors.toml").read_text())
    old = {x["url"]: x for x in json.loads(LIST.read_text())} if LIST.exists() else {}
    new = {}

    def put(domain, item):
        new.setdefault(item["url"], old.get(item["url"]) or {"domain": domain, **item})
    for s in spec["direct"]:
        for u in s["urls"]:
            put(s["domain"], {"title": u.rpartition("/")[2], "url": u, "page": u, "licence": spec["licences"][s["licence"]]})
    for name, source, key in (("ntrs", ntrs, "searches"), ("arxiv", arxiv, "sets"), ("archive", archive, "searches")):
        for s in spec[name]:
            for search in s[key]:
                try:
                    got = list(source(search, s["each"]))
                except Exception as e:
                    print(f"{name} {search!r}: {type(e).__name__} {e}", flush=True)
                    continue
                for item in got:
                    put(s["domain"], item)
                print(f"{name:8} {s['domain']:13} {len(got):3}  {search}", flush=True)
                time.sleep(4)
    LIST.write_text(json.dumps(list(new.values()), ensure_ascii=False, indent=1) + "\n")
    print(len(new), "files listed")


def download(url, seconds=420):
    """The whole file, with a deadline: a stalled connection must not hold up the rest. Tries twice."""
    for last in (False, True):
        end, parts, size = time.time() + seconds, [], 0
        try:
            with fetch(url, 40) as r:
                while size <= MAX_BYTES and (part := r.read(2**18)):
                    parts.append(part)
                    size += len(part)
                    if time.time() > end:
                        raise TimeoutError(f"only {size} bytes in {seconds} s")
            return b"".join(parts)
        except OSError:
            if last:
                raise


def get_one(item, dest):
    from pdfrag.reader import Reader
    name = re.sub(r"[^\w.-]+", "-", urllib.parse.unquote(item["url"].rpartition("/")[2])).removesuffix(".pdf")[:80] + ".pdf"
    path = dest / item["domain"] / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        data = download(item["url"])
        if len(data) > MAX_BYTES or not data[:1024].lstrip().startswith(b"%PDF"):
            raise ValueError("too large" if len(data) > MAX_BYTES else "not a PDF")
        path.with_suffix(".part").write_bytes(data)
        path.with_suffix(".part").rename(path)
        time.sleep(3)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if item.get("sha256") not in (None, digest):
        print("changed since it was listed:", item["url"])
    with Reader(path) as r:
        item.update(file=f"{item['domain']}/{name}", sha256=digest, bytes=path.stat().st_size, pages=r.info["pages"],
                    fetched=item.get("fetched") or datetime.date.today().isoformat())
    return item


def get(dest, domains):
    items = json.loads(LIST.read_text())
    hosts = {}
    for x in items:
        if not domains or x["domain"] in domains:
            hosts.setdefault(urllib.parse.urlsplit(x["url"]).netloc, []).append(x)

    def one_host(todo):  # one download at a time from each site
        for x in todo:
            try:
                get_one(x, dest)
                x.pop("error", None)
                print(f"{x['pages']:5} pages  {x['file']}", flush=True)
            except Exception as e:
                x["error"] = f"{type(e).__name__}: {e}"[:200]
                print("FAILED", x["url"], x["error"], flush=True)
    with cf.ThreadPoolExecutor(6) as pool:
        list(pool.map(one_host, hosts.values()))
    LIST.write_text(json.dumps(items, ensure_ascii=False, indent=1) + "\n")
    good = [x for x in items if x.get("sha256")]
    lines = ["# Where the real PDFs come from", "",
             "Written by `corpus/distractors.py`. These files are not in git; `distractors.json` has their addresses and SHA-256.",
             "They make the library large and hold no answer to a corpus question.", "",
             f"{len(good)} files, {sum(x['pages'] for x in good):,} pages, {sum(x['bytes'] for x in good) / 2**30:.1f} GiB.", "",
             "| Domain | Title | Pages | Licence | Fetched |", "|---|---|---|---|---|"]
    for x in sorted(good, key=lambda x: (x["domain"], x["title"])):
        title = re.sub(r"[\[\]|\n]", " ", x["title"])[:110]
        lines.append(f"| {x['domain']} | [{title}]({x['page']}) | {x['pages']} | {x['licence']} | {x['fetched']} |")
    (HERE / "PROVENANCE.md").write_text("\n".join(lines) + "\n")
    print(lines[5])


if __name__ == "__main__":
    if sys.argv[1] == "find":
        find()
    else:
        get(pathlib.Path(sys.argv[2]).expanduser(), sys.argv[3:])
