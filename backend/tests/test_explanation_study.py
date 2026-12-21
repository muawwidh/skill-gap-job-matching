"""Explanation-quality study: read-only export of shown items and scoring of verdicts."""
import csv
import json
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from app.db.models import CandidateSkill, Job, JobSkill, ProcessingLog
from app.evaluation import explanation_study as study
from tests.test_recommendations import candidate_with_skills, create_job, manager


def _counts(db):
    return tuple(db.scalar(select(func.count()).select_from(m)) for m in (Job, JobSkill, CandidateSkill, ProcessingLog))


def _read(path):
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def test_export_writes_the_top_jobs_items_with_empty_verdicts_and_is_read_only(client, db_session, fake_retrieval,
                                                                               tmp_path):
    staff = manager(client, db_session)
    jobs = [create_job(client, staff, f"Job {n}", "Python\nDocker") for n in range(6)]
    candidate_with_skills(client, "study.person@example.com")
    fake_retrieval["order"] = [UUID(job) for job in reversed(jobs)]
    before = _counts(db_session)

    result = study.export(db_session, "study.person@example.com", tmp_path)
    assert _counts(db_session) == before
    path = tmp_path / "study-person.csv"
    assert result["file"] == str(path) and result["jobs"] == 5
    rows = _read(path)
    assert list(rows[0]) == study.COLUMNS
    assert [int(r["rank"]) for r in rows] == sorted(int(r["rank"]) for r in rows)
    assert {r["job_id"] for r in rows} == set(reversed(jobs[1:]))  # top 5 in retrieval order
    first = [r for r in rows if r["rank"] == "1"]
    assert first[0]["job_id"] == jobs[-1] and first[0]["job_title"] == "Job 5"
    assert [(r["item_type"], r["requirement"], r["skill"]) for r in first] == [
        ("matched", "required", "python"), ("missing", "required", "docker")]
    matched, missing = first
    assert matched["how_matched"] == "same skill name"
    assert matched["job_evidence"] and matched["cv_evidence"]
    assert missing["how_matched"].startswith("not found") and missing["cv_evidence"] == ""
    assert all(r["verdict"] == r["usefulness"] == r["note"] == "" for r in rows)
    # Never overwrites an existing file.
    with pytest.raises(study.StudyError, match="exists"):
        study.export(db_session, "study.person@example.com", tmp_path)


def test_export_refuses_unknown_or_unready_accounts(client, db_session, fake_retrieval, tmp_path):
    with pytest.raises(study.StudyError, match="No account"):
        study.export(db_session, "nobody@example.com", tmp_path)
    client.post("/auth/register", json={"email": "empty@example.com", "full_name": "Synthetic User",
                                        "password": "correct-horse-password"})
    with pytest.raises(study.StudyError):
        study.export(db_session, "empty@example.com", tmp_path)
    assert not any(tmp_path.iterdir())


def test_rows_cover_related_items_languages_and_unreviewed_job_skills():
    job = SimpleNamespace(id=uuid4(), title="Data Engineer", company="Acme")
    coverage = {
        "matched_required": [{"label": "Python", "matched_via": "taxonomy_concept"}],
        "matched_preferred": [],
        "partial_required": [{"label": "SQL", "broader_concept": "databases", "candidate_skill": "PostgreSQL",
                              "reviewed": False}],
        "partial_preferred": [],
        "missing_required": [],
        "missing_preferred": [{"label": "kotlin", "checked_via": "skill_name"}],
        "languages": {"compared": True, "matched": [{"label": "English", "requirement": "required"}],
                      "missing": [{"label": "German", "requirement": "preferred"}]},
    }
    rows = study.rows_for_job("p1", 2, job, coverage, {"sql": "You know SQL.", "python": "Python daily."},
                              {"postgresql": "Built PostgreSQL schemas.", "english": study.HAND_ADDED,
                               "python": "Wrote Python."})
    assert [(r["item_type"], r["requirement"], r["skill"]) for r in rows] == [
        ("matched", "required", "Python"), ("related", "required", "SQL"), ("missing", "preferred", "kotlin"),
        ("language_matched", "required", "English"), ("language_missing", "preferred", "German")]
    related = rows[1]
    assert related["how_matched"] == "related: you have PostgreSQL (same ESCO area: databases)"
    assert related["cv_evidence"] == "Built PostgreSQL schemas." and related["job_evidence"] == "You know SQL."
    assert related["job_skill_reviewed"].startswith("no")
    assert rows[0]["how_matched"] == "same ESCO concept" and rows[0]["job_skill_reviewed"] == "yes"
    assert rows[2]["how_matched"] == "not found (checked by name only)"


def _judged(path, rows):
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=study.COLUMNS)
        writer.writeheader()
        for index, (kind, verdict, useful) in enumerate(rows):
            writer.writerow({**dict.fromkeys(study.COLUMNS, ""), "account": path.stem, "rank": 1 + index // 3,
                             "job_id": f"j{index // 3}", "item_type": kind, "requirement": "required",
                             "skill": f"s{index}", "verdict": verdict, "usefulness": useful})


def test_score_reports_precision_per_item_type_and_related_usefulness(tmp_path):
    _judged(tmp_path / "a.csv", [("matched", "correct", ""), ("matched", "incorrect", ""), ("missing", "correct", ""),
                                 ("related", "correct", "useful"), ("related", "correct", "misleading"),
                                 ("related", "", "")])
    _judged(tmp_path / "b.csv", [("matched", "Correct", ""), ("language_missing", "correct", ""),
                                 ("related", "incorrect", "misleading")])
    result = study.score([tmp_path / "a.csv", tmp_path / "b.csv"])
    assert (result["files"], result["accounts"], result["jobs"]) == (2, 2, 3)
    precision = result["precision"]
    assert (precision["matched"]["correct"], precision["matched"]["judged"], precision["matched"]["rate"]) == (2, 3, 0.6667)
    assert precision["missing"]["rate"] == 1.0 and precision["related"]["rate"] == 0.6667
    assert precision["language_matched"]["rate"] is None and precision["language_missing"]["judged"] == 1
    assert result["related_usefulness"]["useful"] == 1 and result["related_usefulness"]["misleading"] == 2
    assert result["unjudged_rows"] == {"related": 1}
    assert result["precision"]["matched"]["ci95"][0] < 0.6667 < result["precision"]["matched"]["ci95"][1]


def test_score_rejects_invalid_values(tmp_path):
    _judged(tmp_path / "a.csv", [("matched", "maybe", ""), ("missing", "correct", "useful"), ("other", "correct", "")])
    with pytest.raises(study.StudyError) as error:
        study.score([tmp_path / "a.csv"])
    message = str(error.value)
    assert "verdict='maybe'" in message and "usefulness='useful' on a missing item" in message
    assert "item_type='other'" in message


def test_cli_scores_files(tmp_path, capsys):
    _judged(tmp_path / "a.csv", [("matched", "correct", "")])
    assert study.main(["score", str(tmp_path / "a.csv")]) == 0
    assert json.loads(capsys.readouterr().out)["precision"]["matched"]["rate"] == 1.0
    (tmp_path / "bad.csv").write_text("x,y\n1,2\n")
    assert study.main(["score", str(tmp_path / "bad.csv")]) == 1


def test_default_directory_and_file_name():
    from datetime import date

    assert study.default_out_dir(date(2026, 11, 28)).parts[-3:] == ("evaluation", "local", "explanation-study-2026-11-28")
    assert study.account_label("Jane.Doe+test@example.com") == "Jane-Doe-test"
