"""Try ways of writing the answer from evidence that an earlier run collected: the same prompts, other rules, models or settings.

Writes OUT/NAME/DOMAIN-tune-1.json for every try, in the form that eval/grade.py scores."""
import argparse
import copy
import json
import pathlib
import re
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from pdfrag import answer as qa, cites  # noqa: E402
from ask_batch import CHATS, Vram, chat_files  # noqa: E402


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--home", required=True, type=pathlib.Path)
    a.add_argument("--server", required=True)
    a.add_argument("--chat", default="qwen", choices=CHATS)
    a.add_argument("--ctx", type=int, default=16384)
    a.add_argument("--args", default="")
    a.add_argument("--run", required=True, type=pathlib.Path, help="folder of the run with the prompts")
    a.add_argument("--out", required=True, type=pathlib.Path)
    a.add_argument("--tries", type=pathlib.Path, help="Python file with TRIES = {name: {'change': function(messages) -> messages, 'think': bool, 'after': function(text) -> what the user sees, 'run': function(chat, messages) -> text}}")
    a.add_argument("domains", nargs="+")
    a = a.parse_args()
    tries = {"same": {}}
    if a.tries:
        space = {}
        exec(a.tries.read_text(encoding="utf-8"), space)
        tries = space["TRIES"]
    model, mmproj = chat_files(a.home, a.chat)
    vram = Vram()
    with qa.Chat(a.server, model, mmproj, a.ctx, *[x for x in a.args.split(",") if x]) as chat:
        for name, how in tries.items():
            folder = a.out / name
            folder.mkdir(parents=True, exist_ok=True)
            chat.think = how.get("think", False)
            for domain in a.domains:
                run, times = json.loads((a.run / f"{domain}-tune-1.json").read_text(encoding="utf-8")), []
                for x in run["answers"]:
                    prompts = [t[1] for t in x["tools"] if t[0] == "prompt"]
                    if not prompts:
                        continue
                    t = time.perf_counter()
                    talk = how.get("change", lambda m: m)(copy.deepcopy(prompts[-1]))
                    text = how.get("after", str)(how.get("run", lambda c, m: "".join(p for p in c.stream(m) if p))(chat, talk)).strip()
                    times.append(time.perf_counter() - t)
                    x["raw"] = text  # as the model wrote it, to try changes to the mending without the model
                    x["answer"] = cites.mend(qa.grounded(cites.plain(text), json.dumps(talk, ensure_ascii=False)), cites.shown_in(talk[-1]["content"]))
                    # Dates and quotations are added later, where the library databases are available.
                    cited = [n for n in sorted({int(n) for n in re.findall(r"\[(\d+)\]", x["answer"])}) if 1 <= n <= len(x["sources"])]
                    x["citations"] = {str(n): {"doc": x["sources"][n - 1][0], "title": x["sources"][n - 1][1], "page": x["sources"][n - 1][2]} for n in cited}
                    x["cited_pages"] = {str(n): x["sources"][n - 1][3] for n in cited}
                (folder / f"{domain}-tune-1.json").write_text(json.dumps(run, ensure_ascii=False), encoding="utf-8")
                times.sort()
                words = sorted(len(x["answer"].split()) for x in run["answers"])
                print(f"{name:20} {domain:10} writing p50 {times[len(times) // 2]:.1f} s  p95 {times[int(len(times) * .95)]:.1f} s  words p50 {words[len(words) // 2]}"
                      f"  VRAM {vram.peak - vram.start_mb} MiB", flush=True)


if __name__ == "__main__":
    main()
