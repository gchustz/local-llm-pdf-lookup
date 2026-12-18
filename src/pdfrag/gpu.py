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
# CUDA minor releases whose PTX toolchain needs a newer driver series than the major's baseline.
NEEDS_MINOR = {(12, 4): "550", (12, 6): "560", (12, 8): "570", (12, 9): "575"}
QUIET = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


def bundled_version(server):
    """The CUDA (major, minor) version of the runtime beside llama-server, or None for a build without CUDA."""
    folder = pathlib.Path(server).parent
    best = None
    for f in folder.iterdir() if folder.is_dir() else ():
        if m := re.fullmatch(r"cudart64_(\d+)\.dll|libcudart\.so\.(\d+)(?:\.(\d+))?(?:\..*)?", f.name, re.I):
            ver = (int(m[1] or m[2]), int(m[3]) if m[3] else 0)
            if best is None or ver > best:
                best = ver
    return best


def bundled(server):
    """The CUDA major version of the runtime beside llama-server, or None for a build without CUDA."""
    ver = bundled_version(server)
    return ver[0] if ver else None


def bundled_vulkan(server):
    """True when the Vulkan backend library sits beside llama-server."""
    folder = pathlib.Path(server).parent
    return any(re.fullmatch(r"(?:lib)?ggml-vulkan\.(?:dll|so(?:\.\d+)*)", f.name, re.I) for f in (folder.iterdir() if folder.is_dir() else ()))


SOFTWARE_VULKAN = re.compile(r"llvmpipe|lavapipe|swiftshader|softpipe", re.I)


def vulkan_ready(server):
    """True when a Vulkan llama-server sees at least one hardware Vulkan GPU with memory (never software renderers or CPU)."""
    try:
        said = subprocess.run([str(server), "--list-devices"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20, **QUIET).stdout
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return False
    for line in said.splitlines():
        if re.search(r"\bVulkan\d+:", line) and not SOFTWARE_VULKAN.search(line):
            m = re.search(r"(\d+)\s+MiB\s+free", line)
            if m and int(m[1]) > 0:
                return True
    return False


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
    """None when the card and its driver can run the bundled llama.cpp, or when it has no CUDA/Vulkan check to fail. Otherwise what the window says:
    {"title", "why", "do", "kind": "none" | "driver" | "card", "need": driver series, "found": driver version or ""}."""
    ver = bundled_version(server) if server else None
    if ver is None:
        if server and bundled_vulkan(server) and not vulkan_ready(server):
            return {"kind": "none", "need": "", "found": "", "title": "No supported graphics card was found",
                    "why": "PDF Library runs its models on a GPU (NVIDIA CUDA or Vulkan) and never falls back to the processor. No usable Vulkan graphics device was found.",
                    "do": "Install current graphics drivers with Vulkan support (or NVIDIA drivers for CUDA), then start PDF Library again."}
        return None
    major, minor = ver
    need = NEEDS.get(major, NEEDS[max(NEEDS)])  # a newer CUDA than known: at least the newest known one's cards
    need_driver = NEEDS_MINOR.get(ver, need["driver"])
    cuda_label = f"CUDA {major}.{minor}" if minor else f"CUDA {major}"
    known = ver in NEEDS_MINOR or major in NEEDS
    driver_need = f"NVIDIA driver {need_driver} or newer" if known else f"an NVIDIA driver for {cuda_label}"
    after = "then start PDF Library again."
    none = {"kind": "none", "need": need_driver, "found": "", "title": "No NVIDIA graphics card was found",
            "why": f"PDF Library runs its models on an NVIDIA graphics card: {need['cards']} or newer, with {driver_need}."
                   " Either this computer has no such card, or its driver is not installed.",
            "do": f"If this computer has an NVIDIA card, install its driver from {URL} (or with the NVIDIA App), {after}"}
    try:
        d = driver()
        speaks = d.version()
    except (OSError, AttributeError):
        return none
    if speaks < major * 1000 + minor * 10:
        found = number()
        return {"kind": "driver", "need": need_driver, "found": found, "title": "The NVIDIA driver is too old",
                "why": f"PDF Library needs {driver_need}" + (f" ({cuda_label})" if known else "") + ". This computer has "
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
