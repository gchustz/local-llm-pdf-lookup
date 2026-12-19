import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "eval"))
import ux_grade  # noqa: E402


def test_a_minor_point_counts_only_when_two_panelists_name_it():
    assert ux_grade.counted(8, {"A1": "minor", "A2": "minor"}, set()) == 10
    assert ux_grade.counted(8, {"A1": "minor", "A2": "minor"}, {"A1"}) == 9
    assert ux_grade.counted(8, {"A1": "minor", "A2": "minor"}, {"A1", "A2"}) == 8
    assert ux_grade.counted(6, {"A1": "major", "A2": "minor"}, set()) == 6  # a major counts from any one
    assert ux_grade.counted(4, {"A1": "blocker"}, set()) == 4
    assert ux_grade.counted(10, {"A1": "nit"}, {"A1"}) == 10


def test_groups_of_the_matcher_are_checked():
    known = {"A1": ("x",), "A2": ("x",), "B1": ("y",)}
    assert ux_grade.checked([{"points": ["A1", "B1"]}], known) == ""
    assert "unknown" in ux_grade.checked([{"points": ["A1", "C9"]}], known)
    assert "two groups" in ux_grade.checked([{"points": ["A1", "B1"]}, {"points": ["A2", "B1"]}], known)
    assert "alone" in ux_grade.checked([{"points": ["A1", "A2"]}], known)


def test_the_summary_shows_both_scores(tmp_path):
    issue = lambda level: {"severity": level, "picture": "1.png", "what": "w", "better": "b"}  # noqa: E731
    for who, levels in (("x", ["minor", "minor"]), ("y", ["minor"]), ("z", ["major"])):
        (tmp_path / who).mkdir()
        (tmp_path / who / "cook.json").write_text(json.dumps({"surfaces": [{"surface": "s", "score": 8, "issues": [issue(v) for v in levels]}], "task_score": 8, "verdict": ""}))
    (tmp_path / "agreed.json").write_text(json.dumps({"matcher": "m", "tasks": {"cook": [{"points": ["A1", "B1"], "defect": "d"}]}}))
    ux_grade.summary(tmp_path)
    text = (tmp_path / "summary.md").read_text()
    assert "| cook | 8 → 9 | 8 → 9 | 8 | 1 |" in text and "| **mean, counted** | 9.00 | 9.00 | 8.00 | |" in text
    assert text.count("[2 of 3]") == 2 and text.count("not counted") == 1
