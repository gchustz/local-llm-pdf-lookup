"""Entry point of the packaged app."""
import multiprocessing

if __name__ == "__main__":
    multiprocessing.freeze_support()  # the PDF reader and the guard are started from this same program
    import sys

    from pdfrag.__main__ import main
    sys.exit(main())
