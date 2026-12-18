"""Download the openly licensed fonts that the corpus PDFs embed, from the google/fonts repository."""
import json
import pathlib
import sys
import urllib.parse
import urllib.request

# name -> (licence folder/family, file name prefix wanted)
FONTS = {
    "Serif": ("ofl/ebgaramond", "EBGaramond["), "Text": ("ofl/sourceserif4", "SourceSerif4["),
    "Sans": ("ofl/inter", "Inter["), "Condensed": ("ofl/robotocondensed", "RobotoCondensed["),
    "Mono": ("ofl/ibmplexmono", "IBMPlexMono-Regular"), "Typewriter": ("apache/specialelite", "SpecialElite-Regular"),
    "Hand": ("ofl/caveat", "Caveat["), "Hand2": ("ofl/kalam", "Kalam-Regular"), "Display": ("ofl/cinzel", "Cinzel["),
    "Comic": ("ofl/comicneue", "ComicNeue-Regular"), "Blackletter": ("ofl/unifrakturmaguntia", "UnifrakturMaguntia"),
    "JP": ("ofl/notosansjp", "NotoSansJP["), "JPSerif": ("ofl/shipporimincho", "ShipporiMincho-Regular"),
    "Arabic": ("ofl/amiri", "Amiri-Regular"), "ArabicSans": ("ofl/notosansarabic", "NotoSansArabic["),
}


def main(dest):
    dest.mkdir(parents=True, exist_ok=True)
    for name, (folder, prefix) in FONTS.items():
        out = dest / f"{name}.ttf"
        if out.exists():
            continue
        url = f"https://api.github.com/repos/google/fonts/contents/{folder}"
        files = json.load(urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "font-fetch"}), timeout=30))
        item = next(f for f in files if f["name"].startswith(prefix) and f["name"].endswith(".ttf"))
        raw = f"https://raw.githubusercontent.com/google/fonts/main/{folder}/{urllib.parse.quote(item['name'])}"
        out.write_bytes(urllib.request.urlopen(raw, timeout=120).read())
        print(f"{name:12} {item['name']:38} {out.stat().st_size // 1024:6} KB  {folder.split('/')[0]}", flush=True)


if __name__ == "__main__":
    main(pathlib.Path(sys.argv[1]))
