import json
import pathlib
import re

from pdfrag import profiles

SRC = pathlib.Path(profiles.__file__).parent


def test_every_model_with_a_profile_is_pinned_and_one_of_each_kind_is_the_default():
    manifest = json.loads((SRC / "models.json").read_text())
    for kind in ("chat", "search", "ocr"):
        assert sum(bool(p.get("default")) for p in profiles.PROFILES[kind].values()) == 1
        for model, p in profiles.PROFILES[kind].items():
            assert model in manifest and p["name"] and p["measured"] and (kind != "chat" or p["plain"])
            assert profiles.files(manifest, model)[0].endswith(".gguf")


def test_a_setting_without_a_profile_falls_back_to_the_default():
    assert profiles.chosen("chat", "no-such-model") == profiles.default("chat")
    assert profiles.of("search", "some-folder") is profiles.PROFILES["search"][profiles.default("search")]


def test_no_code_names_a_model():
    for f in SRC.glob("*.py"):
        code = "\n".join(line for line in f.read_text().splitlines() if not line.lstrip().startswith("#"))
        assert not re.search(r"[\"'][^\"'\n]*(?:gemma|qwen|mistral|llama-\d)[^\"'\n]*[\"']", code, re.I), f.name


def test_the_package_takes_every_data_file_along():
    spec = (SRC.parents[1] / "packaging/pdfrag.spec").read_text()
    for f in SRC.glob("*.json"):
        assert f"src/pdfrag/{f.name}" in spec, f.name


def test_the_first_level_that_leaves_room_spare_is_chosen():
    p = {"spare_mib": 500, "levels": [{"name": "sharp", "picture_args": [], "need_mib": 9663},
                                      {"name": "light", "ctx": 12288, "picture_args": [], "need_mib": 9000}]}
    assert profiles.level(p, 16384, 10300) == {"name": "sharp", "ctx": 16384, "picture_args": [], "need_mib": 9663}
    assert profiles.level(p, 16384, 10000)["name"] == "light"   # 337 MiB spare is too little
    assert profiles.level(p, 16384, 10000)["ctx"] == 12288      # and the light level reads less at once
    assert profiles.level(p, 8192, 10000)["ctx"] == 8192        # but never more than the setting allows
    assert profiles.level(p, 16384, 9000)["name"] == "light"    # no room for either: the lightest is tried
    assert profiles.level(p, 16384, None)["name"] == "sharp"    # a card that can't be asked
    assert profiles.level({"picture_args": ["-b", 1]}, 8192, 5000) == {"name": "only", "ctx": 8192, "picture_args": ["-b", 1]}
    assert profiles.level(p, 16384, 9000, strict=True) is None   # on a Mac nothing starts that doesn't fit


def test_a_level_that_swaps_is_chosen_only_by_name():
    p = {"spare_mib": 500, "levels": [{"name": "q3", "picture_args": [], "need_mib": 7800},
                                      {"name": "q3swap", "picture_args": [], "need_mib": 7600, "ctx": 12288, "swap": {"ctx": 6144}}]}
    for free in (None, 9000, 8200, 5000):
        assert profiles.level(p, 16384, free)["name"] == "q3"
    assert profiles.level(p, 16384, 8200, lambda x: x["name"] != "q3") is None
    assert profiles.named(p, "q3swap", 16384)["swap"] == {"ctx": 6144} and profiles.swapping(profiles.named(p, "q3swap", 16384))
    gemma = profiles.of("chat", "")
    assert [x["name"] for x in gemma["levels"]][-2:] == ["q3lean", "q3swap"]
    assert profiles.level(gemma, 16384, 1000)["name"] == "q3lean"  # the lightest tried when nothing fits, as before


def test_levels_that_cannot_run_here_are_left_out():
    p = {"spare_mib": 500, "levels": [{"name": "sharp", "picture_args": [], "need_mib": 9663},
                                      {"name": "q3", "model": "smaller-file", "picture_args": [], "need_mib": 7800}]}
    there = lambda x: x.get("model") != "smaller-file"  # the smaller file is not downloaded
    assert profiles.level(p, 16384, 8500)["name"] == "q3"
    assert profiles.level(p, 16384, 8500, there)["name"] == "sharp"           # the lightest that can run is tried
    assert profiles.level(p, 16384, 8500, there, strict=True) is None
    assert profiles.level(p, 16384, 8500, lambda x: False) is None


def test_the_levels_of_every_profile_go_from_heaviest_to_lightest_and_name_pinned_files():
    manifest = json.loads((SRC / "models.json").read_text())
    for p in profiles.PROFILES["chat"].values():
        needs = [x["need_mib"] for x in p.get("levels", []) if x.get("need_mib") is not None and not profiles.swapping(x)]
        assert needs == sorted(needs, reverse=True)
        for x in p.get("levels", []):
            assert x.get("model") is None or x["model"] in manifest


def test_tiers_describers_mmproj_matching_and_best_fit():
    manifest = json.loads((SRC / "models.json").read_text())
    # Substring mmproj matching finds gemma-4-31B-it-mmproj.gguf and returns None for text-only writers
    m31, p31 = profiles.files(manifest, "gemma-4-31b-qat")
    assert m31.endswith(".gguf") and p31 and "mmproj" in p31
    for m in ("gpt-oss-20b-mxfp4", "gpt-oss-120b-mxfp4"):
        mf, pf = profiles.files(manifest, m)
        assert mf.endswith(".gguf") and pf is None
        prof = profiles.of("chat", m)
        assert profiles.describer(prof) in profiles.PROFILES["chat"]
        assert prof.get("reasoning_effort") == "low"
    # fits() and best_fit() respect room_mib and recommended flag
    assert profiles.fits(profiles.of("chat", "gpt-oss-20b-mxfp4"), 16000)
    assert not profiles.fits(profiles.of("chat", "gpt-oss-20b-mxfp4"), 10000)
    assert profiles.fits(profiles.of("chat", "gemma-4-31b-qat"), 24000)
    assert not profiles.fits(profiles.of("chat", "gemma-4-31b-qat"), 16000)
    assert profiles.fits(profiles.of("chat", "gpt-oss-120b-mxfp4"), 80000)
    assert not profiles.fits(profiles.of("chat", "gpt-oss-120b-mxfp4"), 32000)
    # best_fit picks highest recommended tier that fits (12B on <=16 GB, 31B on 24 GB+ / 32 GB+ Mac; unrecommended candidates stay unselected)
    assert profiles.best_fit("chat", None) == "gemma-4-12b-qat"
    assert profiles.best_fit("chat", 10000) == "gemma-4-12b-qat"
    assert profiles.best_fit("chat", 16000) == "gemma-4-12b-qat"
    assert profiles.best_fit("chat", 24000) == "gemma-4-31b-qat"
    assert profiles.best_fit("chat", 96000) == "gemma-4-31b-qat"
