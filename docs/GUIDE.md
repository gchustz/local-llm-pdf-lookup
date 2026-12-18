# PDF Library: getting started

PDF Library searches your own PDF files and answers questions about them. Everything happens on your computer: your files are never sent
anywhere, and after the first download the app works without the internet.

## What you need
- Windows 11, or a Mac with an Apple chip.
- On Windows: an NVIDIA graphics card from the GeForce RTX 20 series or newer, with NVIDIA driver 580 or newer (the app
  bundles CUDA 13, which older drivers can't run; update at nvidia.com/drivers or with the NVIDIA App). Written answers need
  10 GB of graphics memory or more; with less, the app still finds the pages (Settings and help, "Only find the pages"). Without
  such a card or driver the app says so when it starts and runs nothing: it never falls back to the processor.
- 10 GB of free disk space for the app and its models, and room for the index: about half a GB for every 10,000 pages (measured: 395 MB for 17,332 pages).

## Install
1. Windows: double-click `PDF-Library-Setup.exe`. Windows may say that it protected your PC, because the installer is not signed by a
   paid certificate: choose "More info", then "Run anyway". No administrator rights are needed.
   Mac: open `PDF-Library.dmg` and drag PDF Library into Applications. The first time, right-click the app and choose "Open".
2. Start PDF Library. It asks once to download its language models (8 GB, from huggingface.co). You can pause and go on later.

## Add your books
- Library, "Add a folder…": every PDF in it is added, and new or changed files in that folder are added by themselves later.
- Or drop PDF files on the window.
- Each book can be searched as soon as it says "Searchable". Scanned pages take longer. When the computer is idle, the app reads scans
  and pictures more closely, so answers about them get better over the first hours.

## Books you haven't read yet
In the Library, the box "Use in answers" decides which books answers come from. Take it away for books that you haven't read, so that
nothing in them is given away; tick several books and press "Leave out of answers" to do it for many at once. Tick it again when you
have read the book. A box under the question lets you search everything after all.

## Asking
Type a question in your own words, or a few words to search. Matching pages appear at once, the written answer a few seconds later.
Each statement in the answer ends with a number like [1]: click it and the page opens beside the answer, with the passage marked.
The app restates what your books say; it doesn't work things out for you. When two books disagree, it shows both with their dates.

## If something goes wrong
- "Not enough graphics memory": close the game or program that the message names. Written answers start again by themselves; searching works meanwhile.
- "The NVIDIA driver is too old" or "No NVIDIA graphics card was found": install driver 580 or newer from nvidia.com/drivers, restart the computer and start the app again. The message names the driver you have.
- A book that "could not be read": the Library says why. Damaged and password-protected files can't be read.
- The app keeps a log in its library folder (Settings and help shows where).

## Remove
Windows: Settings, Apps, PDF Library, Uninstall. It asks whether to delete the index and the models as well. Your own PDF files are
never changed or deleted. Mac: drag the app to the Trash and delete the library folder that Settings and help names.
