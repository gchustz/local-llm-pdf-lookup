# Surfaces and the tasks that reach them

Every surface that a user can touch, and where a grader can see it. Tasks are in `tools/ux_run.py`, `tools/ux_first.py` (first run)
and `tools/ux_trouble.py` (real faults, made on purpose); pictures are
`<task>/NN-<name>.png` in the round's folder. **A surface without a task counts as failing.**

| Surface | Task | Pictures |
|---|---|---|
| Install on Windows | none yet | |
| Install on macOS | none yet | |
| Uninstall | none yet | |
| First run, before the models are there | first-run | start |
| Model download: progress, pause, failure, going on | first-run | downloading to going-on |
| Empty library, first documents | first-run | welcome, indexing, first-ready |
| Desktop window on macOS: folder dialog, copying, high resolution | `tools/ux_window.py` | window-results, window-covers |
| Desktop window on Windows | none yet | |
| Add files | bookkeeper | adding |
| Add or watch a folder, stop watching | first-run | add-folder, not-watching |
| Drop files on the window | student | dragging, dropped, added |
| A file that is in the library already | student | same-again |
| Indexing progress | bookkeeper | adding |
| Damaged file, file with a password | bookkeeper | problems, password, unlocked |
| Pages that were not read normally | bookkeeper | page-notes |
| Index again | student | index-again |
| Remove documents | bookkeeper | removed |
| Read and unread, one document | student | one-unread, only-unread |
| Read and unread, many at once | researcher | marked-unread, marked-read |
| A better answer in an unread document | researcher | unread-left-out |
| Library: sort, filter | researcher | library, sorted, filtered |
| Library: covers | student | covers, opened, back |
| Results: snippets, thumbnails | technician, tenant | *-results |
| Results: pictures only | researcher | picture-results |
| Results: none found | student | nothing-found |
| Typing errors in a question | tenant | typos |
| Answer while it is written | technician | answer-writing |
| Sources, opening the cited page with the passage marked | technician, tenant, bookkeeper | cited-page, clause, statement |
| A marker leads to the exact place, in every domain | the four above and cook, nurse, historian, learner, trader, collector, game-master | *-page |
| The same on a scanned page | bookkeeper, historian | statement, pay-page, plan-page |
| The same for a picture: the figure is marked | cook, nurse, historian, learner, trader, collector, game-master | photo-page, picture-page, plan-page, chart-page, hours-page, clock-page, poster-page |
| Back to the answer as it was | cook, nurse, historian, learner, trader, collector, game-master | *-back |
| Follow-up question, new conversation | technician, tenant | follow-up |
| Stop, ask again | researcher | ask-again, stopped |
| Save a conversation to a file | student | in the log |
| Copy an answer with its sources, copy a page | technician | answer-copied, copied |
| Question that the documents don't answer | tenant | not-in-documents |
| Viewer: turn pages, zoom | technician, tenant | larger, next-page |
| Viewer: open the PDF in another program | none yet | |
| Settings: answers on and off, memory | settings | settings, answers-off, answers-on |
| Privacy, storage place, help | settings | help |
| Search without answers | settings | search-only |
| Too little memory for the model, model fails to start | trouble | card-full, search-still-works, still-full, starting, runs |
| Disk full | trouble | disk-full, disk-full-library, goes-on |
| The app has stopped | trouble | app-ended |
| Keys only | keyboard | all |
| Screen reader labels, contrast | screen-reader (what the browser hands to a screen reader); automatic check `tools/ux_access.py` | in the log |
| Dark mode, small window | keyboard | all |
| Large monitor, high resolution | settings | all |
