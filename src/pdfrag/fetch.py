"""Download the model files. This is the only part of the app that uses the network, and it runs only when someone starts it.

In the app: the button on the first page. Without the app:  python -m pdfrag --fetch-models
Nothing about the user or the library is sent: these are plain downloads of fixed public files, checked against known sums.
"""
import errno
import hashlib
import shutil
import ssl
import threading
import time
import urllib.error
import urllib.request

SITE = "https://huggingface.co"
PART = 1 << 20


class Stopped(Exception):
    pass


def context():
    """Certificates from the system, or certifi's when the packaged Python has none."""
    c = ssl.create_default_context()
    if not c.cert_store_stats()["x509_ca"]:
        import certifi
        c.load_verify_locations(certifi.where())
    return c


def check(path, want, stop, progress=lambda n: None):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while part := f.read(8 * PART):
            if stop():
                raise Stopped
            h.update(part)
            progress(len(part))
    return h.hexdigest() == want


def one(url, path, size, sha256, stop=lambda: False, progress=lambda have, what: None, tries=6, wait=2.0):
    """Fetch one file, going on from where an earlier attempt stopped. The file gets its real name only once its sum is right."""
    part = path.with_name(path.name + ".part")
    path.parent.mkdir(parents=True, exist_ok=True)
    for n in range(tries):
        have = part.stat().st_size if part.exists() else 0
        if have > size:
            part.unlink()
            have = 0
        try:
            if have < size:
                req = urllib.request.Request(url, headers={"User-Agent": "model-download", **({"Range": f"bytes={have}-"} if have else {})})
                with urllib.request.urlopen(req, timeout=30, context=context() if url.startswith("https") else None) as r:
                    if have and r.status != 206:
                        have = 0  # the server starts again from the beginning
                    with open(part, "ab" if have else "wb") as f:
                        while data := r.read(PART):
                            if stop():
                                raise Stopped
                            f.write(data)
                            have += len(data)
                            progress(have, "downloading")
            if have == size:
                progress(have, "checking")
                if check(part, sha256, stop):
                    part.replace(path)
                    return
                part.unlink()
                raise OSError("the file arrived damaged")
            raise OSError("the connection ended early")
        except urllib.error.HTTPError as e:
            if e.code not in (408, 416, 429, 500, 502, 503, 504) or n == tries - 1:
                raise OSError(f"the download site answered {e.code}") from None
            if e.code == 416:
                part.unlink(missing_ok=True)
        except OSError as e:
            if e.errno == errno.ENOSPC or shutil.disk_usage(path.parent).free < PART * 64:
                raise OSError("the disk is full") from None
            if n == tries - 1:
                raise OSError("the file arrived damaged" if "damaged" in str(e) else "there is no connection to the download site") from None
        progress(part.stat().st_size if part.exists() else 0, "waiting")
        for _ in range(int(min(8, wait * 2 ** n) * 10)):
            if stop():
                raise Stopped
            time.sleep(0.1)


class Download:
    """All files some models need, in one background thread."""

    def __init__(self, folder, models, names):
        self.folder, site = folder, SITE
        self.files = [(m, f, f"{site}/{models[m]['repo']}/resolve/{models[m]['revision']}/{f['name']}") for m in names for f in models[m]["files"]]
        self.total = sum(f["size"] for _, f, _ in self.files)
        self.have, self.what, self.error, self.file = 0, "starting", "", ""
        self.stopping = threading.Event()
        self.seen = [(time.time(), None)]
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        done = 0
        try:
            missing = sum(f["size"] for m, f, _ in self.files if not self._there(m, f))
            got = sum(p.stat().st_size for m, f, _ in self.files if (p := self.folder / m / (f["name"] + ".part")).exists())
            self.folder.mkdir(parents=True, exist_ok=True)
            free = shutil.disk_usage(self.folder).free
            if free < missing - got + 1e9:
                raise OSError(f"The models need {(missing - got) / 1e9:.1f} GB and the disk has {free / 1e9:.1f} GB free")
            for m, f, url in self.files:
                if not self._there(m, f):
                    self.file = f["name"]
                    base = done

                    def progress(have, what):
                        self.have, self.what = base + have, what
                        now = time.time()
                        if now - self.seen[-1][0] > 1:
                            self.seen = (self.seen + [(now, self.have)])[-15:]
                    one(url, self.folder / m / f["name"], f["size"], f["sha256"], self.stopping.is_set, progress)
                done += f["size"]
                self.have = done
            self.what = "done"
        except Stopped:
            self.what = "stopped"
        except Exception as e:
            self.what, self.error = "failed", str(getattr(e, "reason", "") or e)

    def _there(self, m, f):
        p = self.folder / m / f["name"]
        return p.exists() and p.stat().st_size == f["size"]

    def state(self):
        seen = [s for s in self.seen if s[1] is not None]
        speed = (seen[-1][1] - seen[0][1]) / (seen[-1][0] - seen[0][0]) if len(seen) > 2 else 0
        return {"have": self.have, "total": self.total, "what": self.what, "error": self.error, "file": self.file,
                "seconds_left": round((self.total - self.have) / speed) if speed > 0 else None}
