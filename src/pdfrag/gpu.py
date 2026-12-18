"""Can this computer's NVIDIA card run the llama.cpp that came with the app? Asked of the driver itself before any model starts.

The Windows build (and the Linux container) bundles llama.cpp with the CUDA runtime of one major version (cudart64_13.dll, libcudart.so.13).
That runtime needs a driver that speaks its CUDA version (CUDA 13: the 580 series or newer), and CUDA 13 runs only on cards from the
GeForce RTX 20 series (Turing, compute capability 7.5) on. Without them llama.cpp quietly runs everything on the processor, minutes per
answer, so the app says plainly what is wrong and starts nothing instead. Builds without CUDA (Metal on a Mac, the processor) aren't asked.
"""
import ctypes
import os
import pathlib
import re
import shutil
import subprocess
import sys

URL = "nvidia.com/drivers"
# Per CUDA major version: the first driver series that runs it, and the oldest card it supports (compute capability).
NEEDS = {12: {"driver": "528", "cc": (5, 0), "cards": "a GeForce GTX 900 series card"},
         13: {"driver": "580", "cc": (7, 5), "cards": "a GeForce RTX 20 series card"}}
QUIET = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


def bundled(server):
    """The CUDA major version of the runtime beside llama-server, or None for a build without CUDA."""
    folder = pathlib.Path(server).parent
    for f in folder.iterdir() if folder.is_dir() else ():
        if m := re.fullmatch(r"cudart64_(\d+)\.dll|libcudart\.so\.(\d+)(\..*)?", f.name, re.I):
            return int(m[1] or m[2])
    return None


class Driver:
    """The NVIDIA driver's own library (nvcuda.dll, libcuda.so.1): what CUDA version it speaks and which cards it sees."""

    def __init__(self):
        name = "nvcuda.dll" if os.name == "nt" else "libcuda.so.1"
        self.lib = (ctypes.WinDLL if os.name == "nt" else ctypes.CDLL)(name)  # OSError: no NVIDIA driver

    def version(self):
        """CUDA version as the driver gives it: 13000 for 13.0."""
        v = ctypes.c_int(0)
        if self.lib.cuDriverGetVersion(ctypes.byref(v)):
            raise OSError("cuDriverGetVersion failed")
        return v.value

    def cards(self):
        """[(name, (major, minor))] of every NVIDIA card; [] when the driver sees none (cuInit says no device)."""
        if self.lib.cuInit(0):
            return []
        n = ctypes.c_int(0)
        if self.lib.cuDeviceGetCount(ctypes.byref(n)):
            return []
        out = []
        for i in range(n.value):
            dev, major, minor, name = ctypes.c_int(0), ctypes.c_int(0), ctypes.c_int(0), ctypes.create_string_buffer(256)
            self.lib.cuDeviceGet(ctypes.byref(dev), i)
            self.lib.cuDeviceGetName(name, 256, dev)
            self.lib.cuDeviceGetAttribute(ctypes.byref(major), 75, dev)  # CU_DEVICE_ATTRIBUTE_COMPUTE_CAPABILITY_MAJOR
            self.lib.cuDeviceGetAttribute(ctypes.byref(minor), 76, dev)  # ..._MINOR
            out.append((name.value.decode("utf-8", "replace"), (major.value, minor.value)))
        return out


def driver_number():
    """The driver's version as NVIDIA names it (581.57), or "" if nvidia-smi can't tell."""
    smi = shutil.which("nvidia-smi") or next((p for p in (r"C:\Windows\System32\nvidia-smi.exe", r"C:\Program Files\NVIDIA Corporation\NVSMI\nvidia-smi.exe")
                                               if os.name == "nt" and os.path.exists(p)), None)
    if not smi:
        return ""
    try:
        said = subprocess.run([smi, "--query-gpu=driver_version", "--format=csv,noheader"], stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=20, **QUIET).stdout
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return ""
    return (said.split() or [""])[0]


def check(server, driver=Driver, number=driver_number):
    """None when the card and its driver can run the bundled llama.cpp, or when it has no CUDA. Otherwise what the window says:
    {"title", "why", "do", "kind": "none" | "driver" | "card", "need": driver series, "found": driver version or ""}."""
    major = bundled(server) if server else None
    if major is None:
        return None
    need = NEEDS.get(major, NEEDS[max(NEEDS)])  # a newer CUDA than known: at least the newest known one's cards
    driver_need = f"NVIDIA driver {need['driver']} or newer" if major in NEEDS else f"an NVIDIA driver for CUDA {major}"
    after = "then start PDF Library again."
    none = {"kind": "none", "need": need["driver"], "found": "", "title": "No NVIDIA graphics card was found",
            "why": f"PDF Library runs its models on an NVIDIA graphics card: {need['cards']} or newer, with {driver_need}."
                   " Either this computer has no such card, or its driver is not installed.",
            "do": f"If this computer has an NVIDIA card, install its driver from {URL} (or with the NVIDIA App), {after}"}
    try:
        d = driver()
        speaks = d.version()
    except (OSError, AttributeError):
        return none
    if speaks // 1000 < major:
        found = number()
        return {"kind": "driver", "need": need["driver"], "found": found, "title": "The NVIDIA driver is too old",
                "why": f"PDF Library needs {driver_need}" + (f" (CUDA {major})" if major in NEEDS else "") + ". This computer has "
                       + (f"driver {found}" if found else "an older driver") + f", which supports CUDA {speaks // 1000}.{speaks % 1000 // 10} at most.",
                "do": f"Update the driver from {URL} or with the NVIDIA App, restart the computer, {after}"}
    cards = d.cards()
    if not cards:
        return none
    if all(cc < need["cc"] for _, cc in cards):
        name = cards[0][0]
        return {"kind": "card", "need": need["driver"], "found": number(), "title": "This graphics card is too old for PDF Library",
                "why": f"{name} is older than PDF Library supports. It needs {need['cards']} or newer (CUDA compute capability "
                       f"{need['cc'][0]}.{need['cc'][1]}); a newer driver does not change this.",
                "do": "PDF Library can't run its models on this computer. Use it on a computer with a newer NVIDIA card."}
    return None


if __name__ == "__main__":  # python -m pdfrag.gpu PATH-TO-llama-server: what the app would say
    print(check(sys.argv[1]) or "fine")
