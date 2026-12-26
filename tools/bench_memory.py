"""GPU memory and speed of the two models side by side, as the app runs them, in several settings.

  python tools/bench_memory.py --home DIR --server PATH [--chat gemma] "NAME=EMBEDDER OPTIONS / CHAT OPTIONS" ...
Example: "small=-ngl,99,-c,2048,-np,1,NOPICTURES / -ctk,q8_0,-ctv,q8_0". An empty part means the app's own settings; NOPICTURES leaves the part out that reads pictures.
"""
import argparse
import pathlib
import statistics
import sys
import time

ROOT = pathlib.Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "src"))
from pdfrag import answer as qa, engine  # noqa: E402
from ask_batch import CHATS, Vram, chat_files  # noqa: E402

LINE = "On day {n} the fitter opened housing {n} and found the seal worn by {n} hundredths along its outer edge, so spring {n} was replaced. "


def embedder(server, folder, args):
    pictures = "NOPICTURES" not in args
    args = [x for x in args if x != "NOPICTURES"]
    e = engine.Embedder.__new__(engine.Embedder)
    engine.Engine.__init__(e, server, folder / "embeddinggemma-2-Q8_0.gguf", "--embeddings", *(args or ["-c", 8192, "-b", 2048, "-ub", 2048, "-np", 4, "-ngl", 99]),
                           mmproj=folder / "mmproj-embeddinggemma-2-Q8_0.gguf" if pictures else None)
    return e


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--home", required=True, type=pathlib.Path)
    a.add_argument("--server", required=True)
    a.add_argument("--chat", default="gemma", choices=CHATS)
    a.add_argument("--ctx", type=int, default=16384)
    a.add_argument("settings", nargs="+")
    a = a.parse_args()
    model, mmproj = chat_files(a.home, a.chat)
    cut = lambda s: [x for x in s.strip().split(",") if x]
    for item in a.settings:
        name, _, rest = item.partition("=")
        first, _, second = rest.partition("/")
        time.sleep(3)
        vram = Vram()
        with embedder(a.server, a.home / "models/embeddinggemma-2", cut(first)) as emb:
            emb.query("warm up")
            alone = vram.peak - vram.start_mb
            with qa.Chat(a.server, model, mmproj, a.ctx, *cut(second)) as chat:
                out = []
                for k in range(3):  # about 11,000 tokens each, with a new beginning so that nothing is reused
                    talk = [{"role": "user", "content": f"Report {k}. " + "".join(LINE.format(n=n + 1000 * k) for n in range(330)) + "\nWhat was found on the last five days? Answer in five sentences."}]
                    t, first_word, n = time.perf_counter(), None, 0
                    for piece in chat.stream(talk, 300):
                        if isinstance(piece, qa.Read):
                            continue
                        first_word = first_word or time.perf_counter() - t
                        n += 1
                    total = time.perf_counter() - t
                    out.append((first_word, n / max(1e-6, total - first_word)))
                times = []
                for k in range(20):
                    t = time.perf_counter()
                    emb.query(f"how often is spring {k} replaced")
                    times.append((time.perf_counter() - t) * 1000)
                print(f"{name:26} embedder {alone:5} MiB  both {vram.peak - vram.start_mb:6} MiB  first word {statistics.median(x for x, _ in out):.2f} s  {statistics.median(y for _, y in out):.0f} pieces/s"
                      f"  query p50 {statistics.median(times):.0f} ms, longest {max(times):.0f} ms", flush=True)


if __name__ == "__main__":
    main()
