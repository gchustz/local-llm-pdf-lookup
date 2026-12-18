"""Install the Windows package silently into a folder of its own, use it, remove it, and look for anything that stays behind.

  venv\\Scripts\\python app\\tools\\win_setup_check.py SETUP.exe FOLDER MODELS

FOLDER must not exist yet. The program runs with a library of its own (PDFRAG_HOME), never with the one of the person who owns this computer.
"""
import os
import pathlib
import subprocess
import sys
import time
import winreg

ROOT = pathlib.Path(__file__).parents[1]
KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\PDFLibrary"
LINK = pathlib.Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/PDF Library.lnk"


def registered():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, KEY) as k:
            return {name: winreg.QueryValueEx(k, name)[0] for name in ("DisplayName", "InstallLocation", "EstimatedSize")}
    except OSError:
        return None


def say(what, good, more=""):
    print(f"{'ok  ' if good else 'FAIL'} {what} {more}", flush=True)
    return good


def main():
    setup, folder, models = (pathlib.Path(x).resolve() for x in sys.argv[1:4])
    if folder.exists() or registered() or LINK.exists():
        sys.exit("there is already an installed copy, which this check must not touch")
    t = time.time()
    code = subprocess.run(f'"{setup}" /S /D={folder}', timeout=900).returncode  # /D has to come last and without quotes
    app, good = folder / "PDF Library.exe", []
    size = sum(f.stat().st_size for f in folder.rglob("*") if f.is_file()) / 1e6 if folder.exists() else 0
    good.append(say("installed", code == 0 and app.exists(), f"exit code {code}, {time.time() - t:.0f} s, {size:.0f} MB"))
    good.append(say("in the list of programs", (r := registered()) is not None and pathlib.Path(r["InstallLocation"]) == folder, str(r)))
    good.append(say("in the start menu", LINK.exists()))
    try:
        for answers in ("0", "1"):
            t = time.time()
            r = subprocess.run([sys.executable, "-m", "pytest", "-q", str(ROOT / "tests/test_offline.py")], cwd=ROOT, capture_output=True, text=True, timeout=900,
                               env={**os.environ, "PDFRAG_APP": str(app), "PDFRAG_MODELS": str(models), "PDFRAG_ANSWERS": answers})
            last = (r.stdout.strip().splitlines() or ["no output"])[-1]
            good.append(say("indexes, searches" + (", answers" if answers == "1" else "") + ", only local connections", r.returncode == 0 and " passed" in last, f"{last} ({time.time() - t:.0f} s)"))
            if r.returncode:
                print(r.stdout[-2500:])
    finally:
        subprocess.run([str(folder / "Uninstall.exe"), "/S"], timeout=300)  # it goes on in a copy of itself
        for _ in range(60):
            if not folder.exists() and not registered() and not LINK.exists():
                break
            time.sleep(1)
        left = [str(f.relative_to(folder)) for f in folder.rglob("*")][:10] if folder.exists() else []
        good.append(say("removed without a trace", not folder.exists() and not registered() and not LINK.exists(), f"left: {left}" if left else ""))
    sys.exit(0 if all(good) else 1)


if __name__ == "__main__":
    main()
