"""The window says plainly when the NVIDIA card or driver can't run the bundled CUDA llama.cpp, and nothing starts on the processor."""
import pytest

from pdfrag import gpu


def build(tmp_path, runtime="cudart64_13.dll"):
    (tmp_path / "llama-server.exe").write_bytes(b"")
    if runtime:
        (tmp_path / runtime).write_bytes(b"")
    return tmp_path / "llama-server.exe"


def fake(version=13000, cards=(("NVIDIA GeForce RTX 3080", (8, 6)),)):
    class Driver:
        def version(self):
            return version

        def cards(self):
            return list(cards)
    return Driver


def missing():
    raise OSError("nvcuda.dll not found")


def test_the_cuda_version_comes_from_the_bundled_runtime(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    assert gpu.bundled(build(tmp_path / "a")) == 13
    assert gpu.bundled(build(tmp_path / "b", "libcudart.so.12.8.90")) == 12
    assert gpu.bundled_version(tmp_path / "b" / "llama-server.exe") == (12, 8)
    (tmp_path / "c").mkdir()
    assert gpu.bundled(build(tmp_path / "c", "")) is None  # Metal, Vulkan or the processor: nothing to ask


def test_cuda_minor_version_rejects_older_driver_so_linux_can_fall_back_to_vulkan(tmp_path):
    srv = build(tmp_path, "libcudart.so.12.8.90")
    (tmp_path / "libcudart.so.12").write_bytes(b"")
    bad = gpu.check(srv, driver=fake(12050, cards=[("NVIDIA T1000 8GB", (7, 5))]), number=lambda: "555.58.02")
    assert bad is not None and bad["kind"] == "driver" and bad["need"] == "570"
    assert "570 or newer" in bad["why"] and "CUDA 12.8" in bad["why"] and "555.58.02" in bad["why"] and "CUDA 12.5" in bad["why"]
    assert gpu.check(srv, driver=fake(12080, cards=[("NVIDIA T1000 8GB", (7, 5))]), number=lambda: "570.86") is None


def test_a_build_without_cuda_is_never_asked(tmp_path):
    assert gpu.check(build(tmp_path, ""), driver=missing) is None


def test_a_recent_driver_and_card_pass(tmp_path):
    assert gpu.check(build(tmp_path), driver=fake(13010)) is None


def test_an_old_driver_says_which_version_is_needed_and_where_to_get_it(tmp_path):
    bad = gpu.check(build(tmp_path), driver=fake(12080), number=lambda: "566.36")
    assert bad["kind"] == "driver" and bad["title"] == "The NVIDIA driver is too old"
    assert "580 or newer" in bad["why"] and "566.36" in bad["why"] and "CUDA 12.8" in bad["why"]
    assert "nvidia.com/drivers" in bad["do"] and "start PDF Library again" in bad["do"]


def test_a_runtime_newer_than_known_does_not_claim_a_driver_series(tmp_path):
    bad = gpu.check(build(tmp_path, "cudart64_14.dll"), driver=fake(13030), number=lambda: "610.88")
    assert "an NVIDIA driver for CUDA 14" in bad["why"] and "580" not in bad["why"] and "CUDA 13.3 at most" in bad["why"]


def test_an_old_driver_without_nvidia_smi_still_says_what_is_needed(tmp_path):
    bad = gpu.check(build(tmp_path), driver=fake(12040), number=lambda: "")
    assert "580 or newer" in bad["why"] and "an older driver" in bad["why"]


@pytest.mark.parametrize("driver", [missing, fake(13000, cards=())])
def test_no_nvidia_card_or_no_driver_is_said_plainly(tmp_path, driver):
    bad = gpu.check(build(tmp_path), driver=driver)
    assert bad["kind"] == "none" and bad["title"] == "No NVIDIA graphics card was found"
    assert "RTX 20 series" in bad["why"] and "580" in bad["why"] and "nvidia.com/drivers" in bad["do"]


def test_a_card_too_old_for_cuda_13_is_named(tmp_path):
    bad = gpu.check(build(tmp_path), driver=fake(13000, cards=[("NVIDIA GeForce GTX 1080", (6, 1))]), number=lambda: "580.97")
    assert bad["kind"] == "card" and "GTX 1080" in bad["why"] and "7.5" in bad["why"] and "newer driver does not change" in bad["why"]


def test_an_old_card_beside_a_new_one_is_fine(tmp_path):
    assert gpu.check(build(tmp_path), driver=fake(13000, cards=[("Quadro P400", (6, 1)), ("RTX 3080", (8, 6))])) is None


def test_the_app_starts_nothing_and_the_window_says_why(tmp_path, monkeypatch):
    from pdfrag.app import App
    server = build(tmp_path)
    monkeypatch.delenv("PDFRAG_MODELS", raising=False)
    monkeypatch.setenv("PDFRAG_LLAMA", str(server))
    monkeypatch.setattr(gpu, "Driver", fake(12080))
    monkeypatch.setattr(gpu, "driver_number", lambda: "566.36")
    monkeypatch.setattr(gpu.check, "__defaults__", (fake(12080), lambda: "566.36"))
    a = App(tmp_path / "home")
    try:
        monkeypatch.setattr(a, "missing", lambda: [])
        started = []
        monkeypatch.setattr(a, "_start_search", lambda: started.append(1))
        a._run()
        s = a.state()
        assert not started and s["problem"] == "gpu" and not s["ready"]["search"] and not s["ready"]["answers"]
        assert s["trouble"]["title"] == "The NVIDIA driver is too old" and "580 or newer" in s["trouble"]["why"] and "nvidia.com/drivers" in s["trouble"]["do"]
    finally:
        a.close()


def test_a_cuda_build_whose_server_lists_no_card_is_not_run_on_the_processor(tmp_path, monkeypatch):
    from pdfrag import app as appmod
    from pdfrag.app import App
    server = build(tmp_path)
    monkeypatch.delenv("PDFRAG_MODELS", raising=False)
    monkeypatch.setenv("PDFRAG_LLAMA", str(server))
    monkeypatch.setattr(gpu.check, "__defaults__", (fake(13000), lambda: "581.57"))
    monkeypatch.setattr(appmod, "free_memory", lambda _: None)
    a = App(tmp_path / "home")
    try:
        assert a._card_trouble() and a.problem == "gpu" and "no NVIDIA card" in a.trouble["why"]
    finally:
        a.close()


def _linux_bundle(tmp_path):
    """Simulate a bundled Linux app with both CUDA and Vulkan llama-server folders."""
    cuda_dir, vk_dir = tmp_path / "llama/cuda", tmp_path / "llama/vulkan"
    cuda_dir.mkdir(parents=True)
    vk_dir.mkdir(parents=True)
    cuda, vk = cuda_dir / "llama-server", vk_dir / "llama-server"
    cuda.write_bytes(b"")
    (cuda_dir / "libcudart.so.12").write_bytes(b"")
    vk.write_bytes(b"")
    (vk_dir / "libggml-vulkan.so").write_bytes(b"")
    return cuda, vk


def test_linux_prefers_cuda_else_vulkan_and_never_falls_back_to_cpu(tmp_path, monkeypatch):
    import sys
    from pdfrag import app as appmod
    cuda, vk = _linux_bundle(tmp_path)
    orig_check = gpu.check
    monkeypatch.delenv("PDFRAG_LLAMA", raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)

    # 1. Working CUDA driver + card -> picks CUDA
    monkeypatch.setattr(gpu, "check", lambda s, *a, **kw: None if s == cuda else {"kind": "none"})
    monkeypatch.setattr(appmod, "free_memory", lambda s: 8000 * 2**20 if s == cuda else None)
    monkeypatch.setattr(gpu, "vulkan_ready", lambda s: True)
    assert appmod.find_server(tmp_path) == cuda

    # 2. No NVIDIA driver, hardware Vulkan GPU present -> picks Vulkan
    monkeypatch.setattr(gpu, "check", lambda s, *a, **kw: {"kind": "none", "title": "No NVIDIA", "why": "none", "do": "install"} if s == cuda else None)
    monkeypatch.setattr(appmod, "free_memory", lambda s: None)
    assert appmod.find_server(tmp_path) == vk

    # 3. Neither CUDA nor Vulkan hardware GPU -> refuses to start on CPU
    monkeypatch.setattr(gpu, "vulkan_ready", lambda s: False)
    picked = appmod.find_server(tmp_path)
    assert picked == vk
    monkeypatch.setattr(gpu, "check", orig_check)
    bad = gpu.check(vk)
    assert bad is not None and bad["kind"] == "none" and "processor" in bad["why"]


def test_vulkan_ready_rejects_software_renderers(tmp_path, monkeypatch):
    import subprocess
    vk = tmp_path / "llama-server"
    vk.write_bytes(b"")

    def fake_run(cmd, **kw):
        return type("R", (), {"stdout": out})()

    monkeypatch.setattr(subprocess, "run", fake_run)
    out = "Available devices:\n  Vulkan0: llvmpipe (LLVM 18.1.3, 256 bits) (16000 MiB, 16000 MiB free)\n"
    assert not gpu.vulkan_ready(vk)
    out = "Available devices:\n  Vulkan0: AMD Radeon RX 7800 XT (16384 MiB, 15900 MiB free)\n"
    assert gpu.vulkan_ready(vk)
