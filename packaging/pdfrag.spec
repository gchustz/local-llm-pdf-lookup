# Build:  LLAMA=<folder with llama-server> pyinstaller --noconfirm packaging/pdfrag.spec
# The models are not inside: the app downloads them when the user asks for it.
import json
import os
import pathlib
import re
import sys

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = pathlib.Path(SPECPATH).parent
sys.path.insert(0, str(ROOT / "src"))  # for collect_submodules
LLAMA = pathlib.Path(os.environ["LLAMA"])
NAME = "PDF Library"
used = list(json.loads((ROOT / "src/pdfrag/models.json").read_text(encoding="utf-8")))  # every model the app can download: the user picks them
assert used, "models.json lists no models"
win, mac = sys.platform == "win32", sys.platform == "darwin"

# llama.cpp's other command line programs stay out; its libraries and licences come along.
keep = [f for f in LLAMA.iterdir() if f.is_file() and (
    f.stem == "llama-server" or "LICENSE" in f.name.upper() or (f.suffix in (".dll", ".dylib", ".so") or ".so." in f.name) and "-impl" not in f.name
    or "llama-server-impl" in f.name)]
datas = [(str(f), "llama") for f in keep]
datas += [(str(ROOT / "src/pdfrag/web"), "pdfrag/web"), (str(ROOT / "src/pdfrag/models.json"), "pdfrag"), (str(ROOT / "src/pdfrag/profiles.json"), "pdfrag")]
datas += collect_data_files("rapidocr", includes=["*.yaml", "**/*.yaml", "models/*.onnx"])

a = Analysis([str(ROOT / "packaging/start.py")], pathex=[str(ROOT / "src")], datas=datas,
             hiddenimports=["webview", *collect_submodules("pdfrag.packs")], excludes=["torch", "tkinter", "matplotlib", "playwright", "pytest", "reportlab", "IPython", "paddle", "openvino"])
names = {f.name for f in keep}  # PyInstaller also finds llama.cpp's libraries by itself and would add each a second time
a.binaries = [b for b in a.binaries if pathlib.PurePath(b[0]).name not in names or pathlib.PurePath(b[0]).parent.name == "llama"]
a.binaries = [b for b in a.binaries if "videoio_ffmpeg" not in b[0]]  # OpenCV's video part; the app has no videos
sys.path.insert(0, SPECPATH)
import notices  # noqa: E402
text = pathlib.Path(workpath) / "NOTICES.txt"
text.parent.mkdir(parents=True, exist_ok=True)
print("without a licence text:", notices.write(text, [m[0] for m in a.pure] + [b[0].replace("\\", "/").split("/")[0].split(".")[0] for b in a.binaries], LLAMA, ROOT / "src/pdfrag/models.json", used))
a.datas += [("pdfrag/web/notices.txt", str(text), "DATA")]
exe = EXE(PYZ(a.pure), a.scripts, exclude_binaries=True, name=NAME, console=False, upx=False)
out = COLLECT(exe, a.binaries, a.datas, name=NAME, upx=False)
if mac:
    BUNDLE(out, name=f"{NAME}.app", bundle_identifier="local.pdfrag", info_plist={
        "CFBundleShortVersionString": "0.1.0", "NSHighResolutionCapable": True, "LSMinimumSystemVersion": "13.0",
        "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True}})
