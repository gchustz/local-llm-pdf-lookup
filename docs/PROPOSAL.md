# Proposal (draft 2, 2026-12-15)

*A design note from early development, kept for its history. The app as it is now is described in README.md and docs/GUIDE.md.*

A desktop app that searches and answers questions over a personal PDF library, entirely on
the user's machine. This draft was written before the build. Each choice below is marked
**decided** (a licence, size or design argument settles it) or **to measure** (a benchmark
will settle it). File sizes, versions and licences were read from the publishers' pages on
2026-12-15. The only measurements so far are the smoke tests in the next section.

## First measurements (Apple M1, other work running, load about 8)

Small smoke tests with hand-made inputs. They show what works and what is slow, not quality.

| Check | Result |
|---|---|
| EmbeddingGemma 2 in llama-server, text and image in one space | works; 3 of 3 text queries and 3 of 3 image queries ranked the right item first |
| Embedding one query | p50 23 ms on Metal, 68 ms on CPU with 4 threads |
| Embedding one image | about 0.45 s on Metal after the first, 3.6 to 4.0 s on CPU |
| Qwen3-Reranker-0.6B, 24 passages of about 170 words | **about 4.5 s** on Metal |
| Qwen3-Reranker-0.6B, order | 2 of 3 right; it ranked a swamp hag above an innkeeper for "need a creepy innkeeper tonight" |

The reranker can't sit in the fast path on an M1 at that size: it is about 15 times over the
300 ms target by itself. It needs far less text per query, a smaller model, or to be left
out where it doesn't pay for itself. Recall with and without it will decide.

## What changes from the brief

1. **One embedding model for text and images.** The brief has a text embedder plus SigLIP.
   EmbeddingGemma 2 (September 2026, Apache 2.0) puts both in one 768-dimension space with
   0.81 GiB of weights, so "map of a lighthouse" can match a picture directly. It runs in
   llama-server today. To measure: its text recall against Qwen3-Embedding-0.6B, and its
   image recall on our maps.
2. **Newer chat candidates.** Qwen3 8B/14B, Gemma 3 and gpt-oss-20b have successors (below).
3. **LLM enrichment can't be part of ingestion.** 300 books of 100 pages is 30,000 pages. A
   10-hour night allows 1.2 s per page for everything, and one LLM call per page would use
   all of that or more. So a book becomes searchable after the fast pass (text, layout,
   rule-based parsers, embeddings), and LLM work (captions, summaries, entities that rules
   miss) runs afterwards in the background, read books first.
4. **Search results never wait for a routing decision.** Every query shows passages at once.
   The router only decides whether an LLM answer also starts, so a wrong guess costs a
   click and not a bad result.
5. **Held-out queries are used once.** If I read the panel's reasons for a held-out round and
   fix what they name, that set has become a tuning set. Queries will come in numbered
   batches. A batch scores one round, then moves to tuning.

## Architecture

```
PDF files -> ingest workers -> library.db (SQLite) -> search -> web UI (127.0.0.1)
             (one process       FTS5, vectors,        agent  -> streamed answer
              per document)    entities, tables          |
                                                  llama-server (127.0.0.1)
                                                  chat, embed, rerank, OCR
```

### Runtime (decided)
llama.cpp `llama-server`, pinned to build b13335, which ships prebuilt CUDA, Vulkan, Metal
and CPU binaries for our three platforms. It is started with `--offline`, `--no-ui`,
a loopback address and a random API key per launch.

### Chat model (to measure)
The chat model runs entirely on the GPU. System RAM may hold the
index, CPU OCR and the embedder.

| Candidate | Weights | Licence |
|---|---|---|
| Gemma 4 12B, Google's QAT Q4_0 | 6.50 GiB | Apache 2.0 |
| Qwen3.5 9B, Q4_K_M | 5.29 GiB | Apache 2.0 |

Larger mixture-of-experts models (Qwen4 35B-A3B, Inkling 2 Mini) would need their experts in
system RAM. Reconsider them if the GPU-only setup stops improving below 9/10.

Weights at query time with Gemma 4 12B: chat 6.50 + embedder 0.29 + image encoder 0.52 = 7.3
GiB, leaving about 2.2 GiB for KV cache, compute buffers and one CUDA context per process. A
reranker would take 0.6 GiB of that. If it gets tight, the embedder moves to the CPU first:
one query took 68 ms on an M1's CPU, which the 300 ms target can absorb. OCR models load only
during ingestion, when the chat model is unloaded.

### PDF pipeline
- **Open and repair (decided):** pdfium through pypdfium2 for text and rendering; pikepdf
  (qpdf) when pdfium can't open a file. No AGPL code: PyMuPDF stays out.
- **Isolation (decided):** each document runs in its own worker process with a memory cap
  and a per-page timeout. A crash marks that page, and the next worker continues after it.
  Every page ends as `text`, `ocr`, `image-only` or `failed` with a reason.
- **Text quality check (to tune):** a text layer can exist and be garbage. A page falls back
  to OCR when its characters are mostly unmapped, its words don't look like words, or the
  rendered page has far more ink than the text accounts for.
- **OCR (to measure):** RapidOCR (Apache 2.0, CPU) first, then MiniCPM-OCR 1.0 (Apache 2.0)
  or GLM-OCR (MIT) for pages where RapidOCR's confidence is low.
- **Layout (to measure):** own column, heading, sidebar and table detection from glyph
  positions before adding a layout model.
- **Chunks (decided):** follow sections; stat blocks and tables stay whole; every chunk
  keeps its page and its box on the page, so a citation can highlight the source.

### Storage (decided)
One SQLite file per library: FTS5 for BM25, vectors, entities, tables, summaries, page
status and the read flag. A few hundred books is on the order of 100,000 chunks. At 768
dimensions in int8 that is about 77 MB, so an exact scan is a candidate and an approximate
index may not be needed (to measure).

### Queries
- **Fast path, no LLM:** BM25, vector and entity-name search, fused. Typos are handled by
  trigram matching against the library's own names. Filters such as "cr5ish" or "lvl 6" are
  parsed by the domain pack. Fused results show first. A reranker reorders them only if it
  improves recall on the tuning queries and fits the machine's time budget.
- **LLM path (changed after measuring):** no free tool loop. The small model almost never used its
  tools, and it misread pages that were in front of it. Instead: searches planned by the model,
  numbered pages, then an evidence step (exact quotes, what is missing, which pictures to look at),
  one more search if something is missing, and the answer. The app checks every quote against the
  page that it names, corrects the page number, and drops quotes that stand nowhere.
- Queries default to books marked read. If unread books hold a better match, the UI says so
  and doesn't show it as a result.

### Domain packs (decided)
Eleven domains are tested and only `ttrpg` gets a pack. The other ten run on `generic`,
so `generic` has to be good, and it carries what most collections share:
- identifiers kept whole for exact search (error codes, part numbers, clause and form numbers);
- tables stored as rows and columns, joined across pages, with units and footnotes attached;
- figures indexed by picture, caption and the text inside them;
- defined terms and cross-references, so a clause is read with what it points to;
- document dates and "amends" or "replaces" links, so a newer value is shown with the older one.

The quality target is for English. A page in another language must not break indexing.

A pack adds entity schemas, parsers, query filters, prompts and tools. The core imports no
pack, and a test fails if the core mentions a pack's terms. TTRPG is also scored with its pack
turned off, to show how much the pack contributes.

### App and install
Python backend with a local web UI, in a native window through pywebview (BSD), built with
PyInstaller into a folder that needs no Python. I prefer this to Tauri because it removes a
second toolchain. To check: installer size, WebView2 on a clean Windows 11, signing warnings.

## Privacy
- Models are fetched only when the user presses the download button or runs `--fetch-models`. Each file
  is pinned to a commit and a SHA-256. (The first draft kept this out of the app; the UX bar asks for
  progress, failure and resume on the first run, so it is now one module, `fetch.py`.) Nothing else
  in the app opens an outside connection, and `tests/test_offline.py` proves that the app works with
  outside connections forbidden.
- A test runs ingestion, search and chat with outbound network blocked, and another records
  every socket the app and its child processes open and fails on any non-loopback address.
- Listening on 127.0.0.1 doesn't keep out web pages open in the user's browser. The server
  also checks the Host and Origin headers and requires a per-launch token.
- Text inside a PDF is untrusted. The model's tools can only read the library, so an
  instruction hidden in a PDF has nothing harmful to call.

## Validation
As in the brief: eleven domains (`corpus/domains.toml`, 62 documents), each
with a persona and planted contradictions, and the batch rule above.
- **Size of a round:** 11 domains x 32 queries is 352 answers, and three panelists grade each.
- **How sure a 9 is:** with 30 queries and scores that vary by about 1.5 points, a domain mean
  is uncertain by about 0.5 either way (95%). There are 33 panelist-and-domain means, so some
  will land under 9 by luck even when the system is good enough, and some above. Reports will
  show the interval and the low scores, and a domain near the line gets a second fresh batch.
- **Graders:** the builder and one panelist are the same model (Fable), so graders run in fresh
  sessions that see only the rubric, the query, the answer, the ground truth and the retrieved
  sources. Scores are reported per panelist and per domain.
- **VRAM on Windows:** `nvidia-smi` doesn't report memory per process there (it prints N/A), so
  the budget is checked with Windows' per-process GPU memory counters and cross-checked against
  the rise in total memory over the idle desktop.

## Open question
Is 9.5 GB 9,728 MiB as `nvidia-smi` counts it? I'm assuming so.

## Order of work
1. Corpus and query generator with a ground-truth manifest.
2. Ingest to search, end to end on macOS, on a small corpus.
3. Model and OCR benchmarks on macOS and Windows, then the agent loop.
4. Permutation matrix, UI, read/unread, desktop build, network tests.
5. Panel rounds on macOS, Windows and Linux.
