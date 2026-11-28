# tests/test_henschel_fixes.py — HenschelLab/localAdminAgent
#
# Status: APPLIED 28 Nov 2026 on branch fix/summary-csv-and-gradebook-crash-guards.
# No Ollama, no network, no real student data. Synthetic fixtures only.
#
# Covers:
# 1. write_summary_csv with a non-dict rubric field (grade_submissions.py):
#    unpatched it raises AttributeError AFTER all grading and summary.csv
#    is never written; patched it writes the file with an empty cell.
# 2. merge_gradebook with an empty overall_score_out_of_100 cell
#    (merge_gradebook.py main, run as a subprocess through its real CLI):
#    unpatched it raises ValueError and writes no output; patched it
#    writes the output, flags the row for manual review, and leaves the
#    grade cell untouched.
# 3. extract_docx header/footer duplication on linked sections
#    (grading_common.py, GLM's candidate fault #3): a two-section docx
#    whose second section links its header/footer to the previous one
#    must not have the shared header/footer text counted twice.
#
# Run: cd <repo root> && python -m pytest tests/test_henschel_fixes.py -v

import csv
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import grade_submissions as gs
import grading_common as gc


def _cfg():
    return gs.AssignmentConfig(
        label="report",
        filename_prefix="Final Report",
        extensions="pdf|docx",
        rubric_fields=["cover_page", "abstract"],
        system_prompt="test",
        csv_columns=[("cover_page_score", "cover_page", "score"),
                     ("abstract_score", "abstract", "score")],
    )


def _row(cover_page, abstract):
    return {
        "_meta": {"student_id": "1", "filename": "x.docx", "word_count": 100},
        "overall_score_out_of_100": 80,
        "overall_comments": "ok",
        "cover_page": cover_page,
        "abstract": abstract,
    }


# ---------------------------------------------------------------------------
# Fault #1 — write_summary_csv, non-dict rubric field
# ---------------------------------------------------------------------------


def test_write_summary_csv_non_dict_field_writes_file(tmp_path):
    cfg = _cfg()
    rows = [_row("yes", {"score": 5})]
    gs.write_summary_csv(cfg, rows, tmp_path)
    summary = tmp_path / "summary.csv"
    assert summary.exists()
    with summary.open(newline="") as f:
        [out] = list(csv.DictReader(f))
    assert out["cover_page_score"] == ""  # non-dict field -> empty cell
    assert out["abstract_score"] == "5"
    assert out["overall_score_out_of_100"] == "80"


def test_write_summary_csv_well_formed_unchanged(tmp_path):
    cfg = _cfg()
    rows = [_row({"score": 4}, {"score": 5})]
    gs.write_summary_csv(cfg, rows, tmp_path)
    with (tmp_path / "summary.csv").open(newline="") as f:
        [out] = list(csv.DictReader(f))
    assert out["cover_page_score"] == "4"
    assert out["abstract_score"] == "5"


# ---------------------------------------------------------------------------
# Fault #2 — merge_gradebook, empty score cell (real CLI, subprocess)
# ---------------------------------------------------------------------------

GRADEBOOK_HEADER = ["Student ID", "Final Report [Total Pts: 100 Score]"]


def _write_csv(path, header, rows):
    with path.open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        writer.writerows(rows)


def _run_merge(tmp_path, summary_rows, gradebook_rows):
    summary = tmp_path / "summary.csv"
    _write_csv(summary, ["student_id", "filename", "overall_score_out_of_100",
                         "word_count"],
               summary_rows)
    gradebook = tmp_path / "gradebook.csv"
    _write_csv(gradebook, GRADEBOOK_HEADER, gradebook_rows)
    output = tmp_path / "merged.csv"
    proc = subprocess.run(
        [sys.executable, "merge_gradebook.py",
         "--gradebook", str(gradebook),
         "--report-summary", str(summary),
         "--output", str(output)],
        cwd=str(Path(__file__).resolve().parents[1]),
        capture_output=True, text=True)
    return proc, output


def test_merge_gradebook_empty_score_flagged_not_crashed(tmp_path):
    proc, output = _run_merge(
        tmp_path,
        [["123", "a.docx", "", "100"]],
        [["123", ""]])
    assert proc.returncode == 0, proc.stderr
    assert output.exists()
    with output.open(newline="") as f:
        reader = csv.reader(f)
        header = next(reader)
        [row] = list(reader)
    score_idx = header.index("AI_FR_Score_100")
    review_idx = header.index("AI_FR_Needs_Manual_Review")
    grade_idx = header.index("Final Report [Total Pts: 100 Score]")
    assert row[score_idx] == ""  # no score invented
    assert row[review_idx] == "True"
    assert row[grade_idx] == ""  # grade cell untouched
    comments_idx = header.index("AI_FR_Comments")
    assert "overall_score_out_of_100" in row[comments_idx]


def test_merge_gradebook_valid_score_still_autofills(tmp_path):
    proc, output = _run_merge(
        tmp_path,
        [["123", "a.docx", "80", "100"]],
        [["123", ""]])
    assert proc.returncode == 0, proc.stderr
    with output.open(newline="") as f:
        reader = csv.reader(f)
        header = next(reader)
        [row] = list(reader)
    assert row[header.index("Final Report [Total Pts: 100 Score]")] == "80.00"
    assert row[header.index("AI_FR_Needs_Manual_Review")] == "False"


# ---------------------------------------------------------------------------
# Fault #3 — extract_docx, linked-section header/footer duplication
# ---------------------------------------------------------------------------


def _two_section_docx(path):
    from docx import Document
    from docx.section import Section

    doc = Document()
    doc.add_paragraph("Body one")
    section1 = doc.sections[0]
    section1.header.paragraphs[0].text = "Shared header text"
    section1.footer.paragraphs[0].text = "Shared footer text"
    section2 = doc.add_section()
    # A new section links its header/footer to the previous one by
    # default in python-docx (is_linked_to_previous True).
    assert section2.header.is_linked_to_previous
    assert section2.footer.is_linked_to_previous
    doc.add_paragraph("Body two")
    doc.save(str(path))
    return path


def test_extract_docx_linked_sections_not_duplicated(tmp_path):
    docx_path = _two_section_docx(tmp_path / "two.docx")
    result = gc.extract_docx(docx_path)
    assert result.text.count("[header] Shared header text") == 1
    assert result.text.count("[footer] Shared footer text") == 1
    assert "Body one" in result.text
    assert "Body two" in result.text
