"""Download the model files. This is the only part of the app that uses the network, and it runs only when someone starts it.

In the app: the button on the first page. Without the app:  python -m pdfrag --fetch-models
Nothing about the user or the library is sent: these are plain downloads of fixed public files, checked against known sums.
"""
import errno
import hashlib
import http.client
import shutil
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request

SITE = "https://huggingface.co"
PART = 1 << 20
AWAY = {errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ENETDOWN, errno.EHOSTDOWN, errno.ETIMEDOUT, errno.EADDRNOTAVAIL, 10050, 10051, 10060, 10065}  # no network, as each system numbers it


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


def one(url, path, size, sha256, stop=lambda: False, progress=lambda have, what: None, tries=6, wait=2.0, patient=lambda: False, now=None, pausing=lambda seconds: None):
    """Fetch one file, going on from where an earlier attempt stopped. The file gets its real name only once its sum is right.

    patient: a lost connection is tried again until it is back, at most 30 seconds apart, so that a long download left alone goes on by itself (ux-6:
    first run); other failures still end it after `tries`. now: an event that ends the pause between two attempts; pausing: told how long that is."""
    part = path.with_name(path.name + ".part")
    path.parent.mkdir(parents=True, exist_ok=True)
    n = lost = 0  # failures that count against `tries`, and lost connections since something last arrived
    while True:
        away, start = False, part.stat().st_size if part.exists() else 0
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
            raise ConnectionError("the connection ended early")
        except urllib.error.HTTPError as e:
            if e.code not in (408, 416, 429, 500, 502, 503, 504) or n == tries - 1:
                raise OSError(f"the download site answered {e.code}") from None
            if e.code == 416:
                part.unlink(missing_ok=True)
        except (OSError, http.client.HTTPException) as e:
            why = getattr(e, "reason", e)
            away = isinstance(why, (ConnectionError, TimeoutError, socket.gaierror, http.client.HTTPException)) or getattr(why, "errno", None) in AWAY
            if getattr(e, "errno", None) == errno.ENOSPC or shutil.disk_usage(path.parent).free < PART * 64:
                raise OSError("the disk is full") from None
            if n == tries - 1 and not (away and patient()):
                raise OSError("the file arrived damaged" if "damaged" in str(e) else "there is no connection to the download site") from None
        progress(part.stat().st_size if part.exists() else 0, "waiting")
        lost = 1 if (part.stat().st_size if part.exists() else 0) > start else lost + 1
        pause = min(30, wait * 2 ** min(lost, 5)) if away and patient() else min(8, wait * 2 ** n)
        pausing(pause)
        for _ in range(int(pause * 10)):
            if stop():
                raise Stopped
            if now is not None and now.is_set():
                break
            time.sleep(0.1)
        pausing(0)
        if now is not None:
            now.clear()
        if not (away and patient()):
            n += 1


class Download:
    """All files some models need, in one background thread."""

    def __init__(self, folder, models, names):
        self.folder, site = folder, SITE
        self.files = [(m, f, f"{site}/{models[m]['repo']}/resolve/{models[m]['revision']}/{f['name']}") for m in names for f in models[m]["files"]]
        self.total = sum(f["size"] for _, f, _ in self.files)
        self.have, self.what, self.error, self.file = 0, "starting", "", ""
        self.stopping, self.now, self.patient = threading.Event(), threading.Event(), True
        self.seen, self.again = [(time.time(), None)], 0  # again: when the next attempt starts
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
                        if what == "waiting":  # the speed is measured anew: the time without a connection made it "about 19 minutes left" (ux-7)
                            self.seen = [(now, None)]
                        elif now - self.seen[-1][0] > 1:
                            self.seen = (self.seen + [(now, self.have)])[-15:]
                    one(url, self.folder / m / f["name"], f["size"], f["sha256"], self.stopping.is_set, progress, patient=lambda: self.patient, now=self.now, pausing=self._pausing)
                done += f["size"]
                self.have = done
            self.what = "done"
        except Stopped:
            self.what = "stopped"
        except Exception as e:
            self.what, self.error = "failed", str(getattr(e, "reason", "") or e)

    def _pausing(self, seconds):
        self.again = time.time() + seconds if seconds else 0

    def _there(self, m, f):
        p = self.folder / m / f["name"]
        return p.exists() and p.stat().st_size == f["size"]

    def state(self):
        seen = [s for s in self.seen if s[1] is not None]
        speed = (seen[-1][1] - seen[0][1]) / (seen[-1][0] - seen[0][0]) if len(seen) > 2 else 0
        return {"have": self.have, "total": self.total, "what": self.what, "error": self.error, "file": self.file, "again": max(0, round(self.again - time.time())),
                "seconds_left": round((self.total - self.have) / speed) if speed > 0 else None}
