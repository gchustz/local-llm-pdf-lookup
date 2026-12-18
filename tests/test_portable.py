import sys

from pdfrag import app


def test_a_marker_beside_the_program_keeps_everything_next_to_it(tmp_path, monkeypatch):
    exe = tmp_path / "PDF Library" / "PDF Library.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"")
    assert app.portable(exe) is None
    (exe.parent / app.PORTABLE).write_text("Everything this program keeps is in the folder data next to it.\n")
    assert app.portable(exe) == exe.parent / "data"
    monkeypatch.delenv("PDFRAG_HOME", raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    assert app.data_dir() == exe.parent / "data"


def test_run_from_source_is_never_portable(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert app.portable() is None
