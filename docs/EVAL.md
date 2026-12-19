# How the app is measured

Goal: each of three graders gives a mean of at least 9 of 10 in every one of eleven domains, on questions that the builder has not seen.
Only tuning batches are shared. Keep held-out keys, corrections and raw scores local.
The optional generators and graders call external services. Use synthetic material only.
Set `PDFRAG_CORPUS` to the rendered corpus directory or pass `--corpus` when grading.

## Material
- **Documents:** 62 invented PDFs in eleven domains (`corpus/domains.toml`), written by cloud models from a plan of facts
  (`corpus/content/*/*/plan.json`) and printed by us (`corpus/render.py`), about a third of them as scans. `truth.json` says on
  which page each fact is printed and whether it stands in text, a table or a picture.
- **Questions:** `eval/queries/DOMAIN/BATCH.json`, 32 a batch, written in the words of the domain's user from summaries of the documents.
  Types: exact value, lookup, find the source, picture, synthesis, comparison, contradiction, follow-up, overview, unanswerable.
  `tune-*` may be read and used to improve the app. **`held-*` must not be read by whoever builds the app**; a batch that has been
  looked at becomes a tuning batch. Search the question files with `held-*` left out by path. A held batch that has been seen
  is moved to tuning and replaced by new questions written by someone who does not build the app.
- **Noise around it:** 239 public PDFs, 47,674 pages (`corpus/PROVENANCE.md`), which no question is about.

## Measurements, from cheap to dear
| What | Tool | Says |
|---|---|---|
| Reading | `tools/eval_layout.py`, `eval_ocr.py`, `eval/scan_truth.py` | headings, paragraphs, table rows, and full scanned-document word/digit fidelity against `corpus/content/` |
| Search | `tools/eval_search.py` | is the right page among the first k, time |
| Evidence | `tools/eval_evidence.py` | does the prompt that the answer is written from hold the numbers and names of the facts (no chat model needed) |
| Writing | `tools/eval_write.py` | other rules, models or settings on the prompts of an earlier run; keeps the raw answer, so that later changes to the citations can be tried without the model |
| Answers | `tools/ask_batch.py`, `eval/grade.py` | scores by graders, time, GPU memory over idle |
| The whole app | `tools/app_memory.py` | GPU memory and waiting times while it adds, describes and answers at once |
| Large library | `tools/scale.py`, `tools/join.py` | pages a minute, size, page statuses; then search and answers with the noise around them |
| Markers | `tools/eval_places.py`, `eval/line_places.py` | are the lines that a marker leads to the right ones |

**Rule for reading changes (18 December 2026):** Any change to how pages are read (OCR, scan cleanup, resolution, picture prompts) must be checked **before it is merged** by comparing the full stored text of every scanned corpus document with the original corpus text (`eval/scan_truth.py AFTER_DIR --before BEFORE_DIR`), run on the target graphics card, reporting words and digits not in the original for before and after. A few spot-checked words or a Mac run are not enough.

The evidence bench runs the app's own code up to the writing step and needs no grader. Use it first. If the facts are in the prompt and the
answer is still wrong, the writing step is at fault.

## What counts as a right answer
The app finds what the documents say and restates it with the page. A question that needs a
conclusion gets the passages and a note that the user has to draw it; sources that differ are shown side by side with their dates.
Keys and the graders' rubric say the same.

## Grading
`eval/grade.py` shows a grader the question, the true facts with their pages, a reference answer, the app's answer, the full text of the pages that
it cites and what their pictures show. Scores: useful, grounded, coverage, overall (the rubric is in the file). Graders are scripted,
have no tools and see eight answers at a time. Tuning uses one grader (GPT-6.3 Astra); the panel is GPT-6.3 Astra, Gemini Neon and Claude Opus (Claude Fable in the first rounds).

How far to trust a number:
- The mean of one batch of 32 is uncertain by about 0.9 (95 %). Two versions are compared question by question, which is still
  uncertain by about 0.7 for two batches. A gain of a few tenths needs more domains, not a second look at the same one.
- A third of the first keys were wrong or asked for reasoning, because the model that wrote them saw only summaries of the facts.
  Every batch now goes through `eval/check_keys.py` before it is used.

## Corrected keys
`eval/check_keys.py`: GPT-6.3 Astra reads the whole documents and proposes corrections, each with quotes that must stand there word for word; a second
model (Gemini Neon) reads the same documents and accepts or refuses. The quotes stay with the question (`proof`) and the graders see them.
What changed and why is recorded with each correction in the development repository. No question was reworded in legal and medical. For held-out batches the tool prints
only counts, and the builder reads neither the batch nor its fixes.

| Tuning batch | keys changed of 32 | wrong | asked for reasoning |
|---|---|---|---|
| legal | 15 | 9 | 6 |
| medical | 13 | 9 | 4 |
| technical | 10 | 9 | 1 |
| home | 6 | 3 | 3 |
| finance | 12 | 10 | 2 |
| ttrpg | 7 | 6 | 1 |
| academic | 14 | 10 | 4 |
| historical | 7 | 3 | 4 |
| government | 16 | 11 | 5 |
| visual | 10 | 6 | 4 |
| education | 7 | 5 | 2 |

A risk that stays: GPT-6.3 Astra both corrects the keys and grades the tuning runs. The panel's other two graders judge the held-out rounds as well.
