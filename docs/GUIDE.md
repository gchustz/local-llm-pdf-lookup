# PDF Library: getting started

PDF Library searches your own PDF files and answers questions about them. Everything happens on your computer: your files are never sent
anywhere, and after the first download the app works without the internet.

## What you need
- Windows 10 or 11, macOS 13 or later on Apple silicon (at least 16 GB unified memory), or Linux (x86_64).
- On a base M1 16 GB Mac (measured): the app runs GPU-only through Metal; page search is instant and written answers take about 60 s median (80 s slowest). Close other large apps or switch to "Only find the pages" when memory is tight. On 16 GB Macs, first-run downloads include the lighter Q3 chat file as well (~15.3 GB total).
- On Windows: an NVIDIA graphics card from the GeForce RTX 20 series or newer, with NVIDIA driver 580 or newer (the app
  bundles CUDA 13, which older drivers can't run; update at nvidia.com/drivers or with the NVIDIA App). Written answers need
  10 GB of graphics memory or more; with less, the app still finds the pages (Settings and help, "Only find the pages"). Without
  such a card or driver the app says so when it starts and runs nothing: it never falls back to the processor.
- On Linux (x86_64): an NVIDIA graphics card (GeForce RTX 20 series / Turing or newer, NVIDIA driver 550 or newer for the bundled CUDA 12.4 runtime) or an AMD, Intel or NVIDIA GPU with hardware Vulkan drivers. The app picks CUDA automatically when available, otherwise Vulkan, and never falls back to the processor. For written answers under a minute, use a 10 GB+ GPU of the GeForce RTX 3080 / 3090 class (measured ~5 s median, under 14 s p95; a base M1 16 GB Mac is at the limit, about 60 s median and 80 s at the slowest). Smaller 8 GB Turing cards such as an NVIDIA T1000 are below the recommended hardware for the under-a-minute target (the app chooses a smaller model by itself; about 3 minutes per answer); use "Only find the pages" for instant search on smaller cards.
- 12 GB of free disk space for the app and its models (18 GB on a 16 GB Mac), and room for the index: about half a GB for every 10,000 pages (measured: 395 MB for 17,332 pages).

## Install
1. Windows: double-click `PDF-Library-Setup-0.2.2-beta.exe` (or unzip `PDF-Library-Portable-0.2.2-beta.zip` anywhere and start "PDF Library" in it). Windows may say that it protected your PC, because the installer is not signed by a
   paid certificate: choose "More info", then "Run anyway". No administrator rights are needed.
   Mac: open `PDF-Library-0.2.2-beta.dmg` and drag PDF Library into Applications. The first time, right-click the app and choose "Open".
   Linux: unpack `PDF-Library-linux-x86_64-0.2.2-beta.tar.gz` and run `"./PDF Library/PDF Library"` (if your system has no desktop webview toolkit installed, the app opens in your web browser and prints its local `127.0.0.1` address).
2. Start PDF Library. It asks once to download its language models (9.5 GB, from huggingface.co). You can pause and go on later.

## Add your books
- Library, "Add a folder…": every PDF in it is added, and new or changed files in that folder are added by themselves later.
- Or drop PDF files on the window.
- Each book can be searched as soon as it says "Ready". Scanned pages take longer. When the computer is idle, the app reads scans
  and pictures more closely, so answers about them get better over the first hours.

## Books you haven't read yet
In the Library, the switch "In answers" decides which books answers come from. Turn it off for books that you haven't read, so that
nothing in them is given away; tick several books and press "Leave out of answers" to do it for many at once. Turn it on again when you
have read the book. A box under the question lets you search everything after all.

## Asking
Type a question in your own words, or a few words to search. Matching pages appear at once, the written answer a few seconds later.
Each statement in the answer ends with a number like [1]: click it and the page opens beside the answer, with the passage marked.
The app restates what your books say; it doesn't work things out for you. When two books disagree, it shows both with their dates.

## For game masters (TTRPG)
If you use PDF Library for tabletop RPG books, adventures and zines, turn on the mode for tabletop role-playing books so it recognises game blocks and tables directly.

- **Switch it on:** open **Settings and help**, find **Library type**, and choose **Tabletop role-playing books (TTRPG)** (no restart needed). Switch before you add your PDFs; for books already in the library, open **Library**, tick them, and press **Refresh from file** so stat blocks, spells, magic items and tables are indexed. You can also turn off **In answers** for adventures or sourcebooks you don't want mixed into tonight's session.
- **What it finds:** monster and NPC stat blocks (CR, AC, HP, speeds, attacks, save DCs, legendary and lair actions), spells and errata revisions, magic items (rarity, attunement, charges, value), random and encounter/rumour tables (d4–d100), locations, and district NPC rosters—across single-column, two-column and scanned PDFs.
- **What to ask:** shorthand and casual prep questions work out of the box, for example:
  - *"what is the AC and HP of the bone hound?"*
  - *"undead around CR 5 in my books"* or *"level 2 abjuration spells"*
  - *"which NPCs are in the harbour district?"*
  - *"roll table for wilderness encounters at night"* or *"which book has the tavern generator?"*
  - *"compare the bog troll and ash wraith"*
  - *"pull everything on the marsh hag across my books"*
- **Limits:** the app only restates what is printed in your PDFs—it will not invent missing stats or lair actions, roll dice, or make a rulings call. When two books disagree (for instance a monster with two CRs), it lists both with their titles and dates so you can choose for your table (explicit errata is shown first). Tiny map labels, faded scans and fine details in illustrations can still be misread, so click the `[1]` link to verify key numbers or drawings before play.

## If something goes wrong
- "Close … to get written answers", or "not enough graphics memory is free": close the game or program that the message names. Written answers start again by themselves; searching works meanwhile.
- "The NVIDIA driver is too old" or "No NVIDIA graphics card was found": install driver 580 or newer from nvidia.com/drivers, restart the computer and start the app again. The message names the driver you have.
- A book that "could not be read": the Library says why. A locked file can be opened there with its password. The password is never saved: after a restart you can still search and ask about the document, and the app asks for the password again before it shows its pages. A damaged file can't be read.
- The app keeps a log in its library folder (Settings and help shows where).

## Remove
Windows: Settings, Apps, PDF Library, Uninstall. It asks whether to delete the index and the models as well. Your own PDF files are
never changed or deleted. Mac: drag the app to the Trash and delete the library folder that Settings and help names. Linux: delete the unpacked `PDF Library` folder and the data folder named in Settings and help (by default `~/.local/share/pdfrag`).
