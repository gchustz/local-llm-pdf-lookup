"""The model servers must not outlive the app, even when it is killed."""
import os
import pathlib
import signal
import subprocess
import sys
import time

import psutil
import pytest

from pdfrag import engine

ROOT = pathlib.Path(__file__).parent.parent
APP = """
import subprocess, sys, time
sys.path.insert(0, {src!r})
from pdfrag import guard
if __name__ == "__main__":
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    guard.protect(p.pid)
    print(p.pid, flush=True)
    {end}
"""


def run(tmp_path, end, kill):
    f = tmp_path / "app.py"
    f.write_text(APP.format(src=str(ROOT / "src"), end=end))
    app = subprocess.Popen([sys.executable, str(f)], stdout=subprocess.PIPE, text=True)
    family = [psutil.Process(app.pid)]
    try:
        child = psutil.Process(int(app.stdout.readline()))
        family += [child, *family[0].children(recursive=True)]
        time.sleep(1.5)
        if kill:
            assert child.is_running()
            os.kill(app.pid, getattr(signal, "SIGKILL", signal.SIGTERM))
        app.wait(20)
        gone, alive = psutil.wait_procs(family, timeout=10)
        assert not alive
    finally:  # a failed test leaves nothing behind either
        for p in family:
            try:
                p.kill()
            except psutil.Error:
                pass
        app.wait(5)


def test_killed_app_takes_its_servers_along(tmp_path):
    run(tmp_path, "time.sleep(60)", True)


def test_normal_exit_takes_them_along_too(tmp_path):
    run(tmp_path, "time.sleep(1)", False)


def test_server_is_ended_when_its_start_fails(tmp_path, monkeypatch):
    """Once, a script without a main guard failed right after the server had started, and the server stayed for hours."""
    started = []
    popen = subprocess.Popen

    def fake(cmd, **kw):
        started.append(popen([sys.executable, "-c", "import time; time.sleep(60)"]))
        return started[-1]

    def broken(pid):
        raise RuntimeError("no new process now")
    monkeypatch.setattr(engine.subprocess, "Popen", fake)
    monkeypatch.setattr(engine.guard, "protect", broken)
    with pytest.raises(RuntimeError):
        engine.Engine("server", tmp_path / "model.gguf")
    assert started[0].wait(5) is not None
