# PDF Library

Search a folder of PDFs and get a short answer with links to the pages it came from.
Click a numbered citation to open the PDF at the highlighted passage. You can also
look for pictures, search scanned pages and choose which books to include in answers.

For tabletop RPG books, set **Library type** to **Tabletop role-playing books (TTRPG)** under
**Settings and help** before adding them: the app then also finds stat blocks, spells,
magic items and random tables, and cites the page each comes from.

**Your library stays on your computer.** After the initial model download, the app
runs fully locally and works offline. Its servers listen only on `127.0.0.1` (an optional `--serve ADDRESS` mode, off by default, listens instead on an address of a private VPN in the shared CGNAT range, for use from your own other devices).
It sends no telemetry and uses no cloud inference.

## Install from GitHub Releases

Open **Releases** on this repository and expand **Assets** on the latest release.
Choose the file for your system (the version number is part of each name).

| Platform | Install |
| --- | --- |
| Windows 10 or 11 | Download and run `PDF-Library-Setup-<version>.exe` (installs for your user, no admin prompt), or unzip `PDF-Library-Portable-<version>.zip` anywhere to keep everything in one folder. Needs an NVIDIA GPU from the GeForce RTX 20 series on and NVIDIA driver 580 or newer (it bundles the CUDA 13 runtime). Written answers need at least 10 GB of VRAM; with less you can use page search alone. On an older driver or without an NVIDIA GPU the app says so at start and runs nothing on the processor. |
| macOS 13 or later, Apple silicon | Open `PDF-Library-<version>.dmg` and drag **PDF Library** to Applications. On first launch (ad-hoc signed builds), right-click the app and choose **Open**. Needs Apple silicon with at least 16 GB unified memory (measured on a base M1 16 GB: GPU-only through Metal, page search is instant, written answers take about 60 s median and 80 s slowest). |
| Linux (x86_64) | Download and unpack `PDF-Library-linux-x86_64-<version>.tar.gz`, then run `"./PDF Library/PDF Library"`. Bundles both CUDA 12.4 (NVIDIA GeForce RTX 20 series / Turing or newer, driver 550 or newer) and Vulkan (AMD, Intel or NVIDIA GPUs with hardware Vulkan drivers) and picks the GPU backend automatically at start. Written answers under a minute need a 10 GB+ card such as an NVIDIA GeForce RTX 3080 / 3090 class GPU (measured ~5 s median, under 14 s p95). Smaller 8 GB workstation cards such as an NVIDIA T1000 can run page search or the lighter `PDFRAG_LEVEL=q3swap` mode (~190 s per answer, below recommended hardware for the under-a-minute target). Without a supported GPU it says so at start and never falls back to the processor. |

Allow about 12 GB of disk space for the app and its models, plus space for your
index. On first launch, approve the model download from Hugging Face (about 9.5 GB).
The app checks the files against pinned SHA-256 hashes. Open **Library**, choose
**Add a folder**, then try a question when a book is searchable.
See the [getting started guide](docs/GUIDE.md) for more details.

## Build from source

You need [uv](https://docs.astral.sh/uv/), Python 3.12–3.14 (the project pins
3.14) and a matching build of llama.cpp **b13335** with `llama-server` and its
shared libraries. Use Metal on Apple silicon, CUDA on Windows, or CUDA / Vulkan
on Linux.

From the repository root, run `uv sync --frozen`. Set `PDFRAG_LLAMA` to the full path
of the executable. For example, in a POSIX shell run
`export PDFRAG_LLAMA=/path/to/llama-server`. In PowerShell run
`$env:PDFRAG_LLAMA = 'D:\llama\b13335\llama-server.exe'`.

```sh
uv run python -m pdfrag --fetch-models
uv run python -m pdfrag
```

Add `--browser` to the second command for the web interface. Set `PDFRAG_HOME`
to change the library and index location, or `PDFRAG_MODELS` for model storage.

To build an installer, keep the llama.cpp libraries and licence files beside the
server executable.

- On macOS, run `packaging/build_mac.sh /path/to/llama /path/to/output` from
  the repository root. The disk image is written to the output directory.
- On Linux (x86_64), run `packaging/build_linux.sh /path/to/cuda-llama /path/to/vulkan-llama /path/to/output`
  from the repository root to create `PDF-Library-linux-x86_64.tar.gz`.
- On Windows, put the checkout in `app` alongside `llama\b13335` and
  `nsis-3.13`. From `app` in PowerShell, run `$env:UV_PROJECT_ENVIRONMENT = '..\venv'`
  and `uv sync --frozen`. From the parent directory run
  `.\app\packaging\build_windows.cmd` to create `build\PDF-Library-Setup.exe`.

Run `uv run pytest -q tests` for the test suite. The offline integration test
requires models. The optional corpus generators and graders use external model
services for synthetic test data only. Never give them your own PDFs or library.

## Limits

- Answers can miss facts or misread a scan. Check the cited page before relying
  on an answer. Search and summaries are tuned for English.
- At this model size, fine picture details such as clock hands, small initials and
  exact counts are unreliable.
- On a base M1 16 GB Mac, memory is tight and written answers take about 60 s median (80 s slowest) while page search is instant. Close other large apps or switch to **Only find the pages** when memory is tight.
- On an entry-level 8 GB Turing GPU such as an NVIDIA T1000 on Linux (`PDFRAG_LEVEL=q3swap`), written answers take about 190 s (below the recommended hardware for the under-a-minute target). Measured on an NVIDIA GeForce RTX 3090: about 6 s median for a whole answer (under 14 s p95) with the 10 GB settings; a 10 GB RTX 3080 has less memory bandwidth and is estimated at a little slower and Apple silicon 16 GB+ Macs (~60 s median on base M1).

AI agents wrote most of this project. It is provided **as is**, without warranty,
under the [MIT licence](LICENSE). Third-party software and models have their own licences.
