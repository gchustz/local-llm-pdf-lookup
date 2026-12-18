# PDF Library

Search a folder of PDFs and get a short answer with links to the pages it came from.
Click a numbered citation to open the PDF at the highlighted passage. You can also
look for pictures, search scanned pages and choose which books to include in answers.

**Your library stays on your computer.** After the initial model download, the app
runs fully locally and works offline. Its servers listen only on `127.0.0.1`.
It sends no telemetry and uses no cloud inference.

## Install from GitHub Releases

Open **Releases** on this repository and expand **Assets** on the latest release.
Choose the installer for your system when available.

| Platform | Install |
| --- | --- |
| Windows 11 | Download and run `PDF-Library-Setup.exe`. Needs an NVIDIA GPU from the GeForce RTX 20 series on and NVIDIA driver 580 or newer (it bundles the CUDA 13 runtime). Written answers need at least 10 GB of VRAM; with less you can use page search alone. On an older driver or without an NVIDIA GPU the app says so at start and runs nothing on the processor. |
| macOS 13 or later, Apple silicon | Open `PDF-Library.dmg` and drag **PDF Library** to Applications. |

Allow about 10 GB of disk space for the app and its models, plus space for your
index. On first launch, approve the model download from Hugging Face (about 8 GB).
The app checks the files against pinned SHA-256 hashes. Open **Library**, choose
**Add a folder**, then try a question when a book is searchable.
See the [getting started guide](docs/GUIDE.md) for more details.

## Build from source

You need [uv](https://docs.astral.sh/uv/), Python 3.12–3.14 (the project pins
3.14) and a matching build of llama.cpp **b13335** with `llama-server` and its
shared libraries. Use Metal on Apple silicon or CUDA on Windows. Linux is
experimental and has no packaged installer here.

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
- Memory is tight on 16 GB Macs. Close other large apps or use page search alone.

AI agents wrote most of this project. It is provided **as is**, without warranty,
under the [MIT licence](LICENSE). Third-party software and models have their own licences.
