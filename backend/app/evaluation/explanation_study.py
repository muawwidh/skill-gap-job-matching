"""Export the explanations shown for a candidate's top jobs, and score the verdicts."""
import argparse
import csv
import json
import math
import re
import sys
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import CandidateProfile, User
from app.services.matching_service import (
    CHECKED_VIA_NAME, JOB_ASSESSED_TYPES, MATCHED_VIA_CONCEPT, MatchingService, _job_groups)

REPO_ROOT = Path(__file__).resolve().parents[3]
TOP_JOBS = 5
COLUMNS = ["account", "rank", "job_id", "job_title", "company", "item_type", "requirement", "skill", "how_matched",
           "job_skill_reviewed", "job_evidence", "cv_evidence", "verdict", "usefulness", "note"]
ITEM_TYPES = ("matched", "related", "missing", "language_matched", "language_missing")
VERDICTS = ("correct", "incorrect")
USEFULNESS = ("useful", "misleading")
HAND_ADDED = "(added by hand on My profile)"


class StudyError(ValueError):
    pass


def default_out_dir(today: date | None = None) -> Path:
    return REPO_ROOT / "evaluation" / "local" / f"explanation-study-{(today or date.today()).isoformat()}"


def account_label(email: str) -> str:
    """File-safe account name: the local part of the e-mail."""
    return re.sub(r"[^A-Za-z0-9_-]+", "-", email.split("@")[0]).strip("-") or "account"


def _first_evidence(skills, keys_of) -> dict[str, str]:
    found: dict[str, str] = {}
    ordered = sorted(skills, key=lambda s: (getattr(s, "requirement_type", "") != "required", s.normalized_text))
    for skill in ordered:
        text = " ".join((skill.evidence_sentence or "").split())
        if not text and getattr(skill, "source", "") in ("manual", "language_manual"):
            text = HAND_ADDED
        for key in keys_of(skill):
            if text and key and key.casefold() not in found:
                found[key.casefold()] = text
    return found


def rows_for_job(account: str, rank: int, job, coverage: dict, job_evidence: dict[str, str],
                 cv_evidence: dict[str, str], group_names: dict[str, set[str]] | None = None) -> list[dict]:
    """One row per item shown for this job, in display order."""
    group_names = group_names or {}

    def lookup(evidence: dict[str, str], label: str) -> str:
        for key in [label, *sorted(group_names.get(label, ()))]:
            if key.casefold() in evidence:
                return evidence[key.casefold()]
        return ""

    def row(item_type, requirement, entry, how, cv=""):
        reviewed = entry.get("reviewed", True)
        return {"account": account, "rank": rank, "job_id": str(job.id), "job_title": job.title,
                "company": job.company or "", "item_type": item_type, "requirement": requirement,
                "skill": entry["label"], "how_matched": how,
                "job_skill_reviewed": "yes" if reviewed else "no (automatically extracted)",
                "job_evidence": lookup(job_evidence, entry["label"]), "cv_evidence": cv,
                "verdict": "", "usefulness": "", "note": ""}

    rows = []
    for requirement in ("required", "preferred"):
        for entry in coverage[f"matched_{requirement}"]:
            how = ("same ESCO concept" if entry["matched_via"] == MATCHED_VIA_CONCEPT else "same skill name")
            rows.append(row("matched", requirement, entry, how, lookup(cv_evidence, entry["label"])))
    for requirement in ("required", "preferred"):
        for entry in coverage[f"partial_{requirement}"]:
            how = (f"related: you have {entry['candidate_skill']} "
                   f"(same ESCO area: {entry['broader_concept']})")
            rows.append(row("related", requirement, entry, how, lookup(cv_evidence, entry["candidate_skill"])))
    for requirement in ("required", "preferred"):
        for entry in coverage[f"missing_{requirement}"]:
            how = ("not found (checked by name only)" if entry["checked_via"] == CHECKED_VIA_NAME
                   else "not found (checked by ESCO concept and name)")
            rows.append(row("missing", requirement, entry, how))
    languages = coverage.get("languages") or {}
    if languages.get("compared"):
        for entry in languages["matched"]:
            rows.append(row("language_matched", entry["requirement"], entry, "language in your profile (by name)",
                            lookup(cv_evidence, entry["label"])))
        for entry in languages["missing"]:
            rows.append(row("language_missing", entry["requirement"], entry, "language not in your profile"))
    return rows


def export(db: Session, email: str, out_dir: Path, name: str | None = None, top: int = TOP_JOBS) -> dict:
    """Write one candidate's rows to a CSV file; never overwrites."""
    user = db.scalar(select(User).where(User.email == email))
    if user is None:
        raise StudyError("No account with that e-mail.")
    profile = db.scalar(select(CandidateProfile).where(CandidateProfile.user_id == user.id))
    if profile is None:
        raise StudyError("The account has no candidate profile.")
    name = name or account_label(email)
    path = out_dir / f"{name}.csv"
    if path.exists():
        raise StudyError(f"{path} exists; choose another --name or directory.")

    service = MatchingService(db)
    recommendations = service.list_my_recommendations(user, 1, top)
    if recommendations["status"] != "ready":
        raise StudyError(f"Matches are not available for this account: {recommendations['status']}.")
    repository = service.repository
    candidate_skills = repository.list_matchable_candidate_skills(profile.id)
    candidate_concepts = repository.approved_skill_concepts("candidate", candidate_skills)
    cv_evidence = _first_evidence(candidate_skills, lambda s: [
        candidate_concepts[s.id][1] if s.id in candidate_concepts else None, s.normalized_text])
    rows = []
    for item in recommendations["results"]:
        job = item["job"]
        job_skills = repository.list_matchable_job_skills(job.id, include_unreviewed=True)
        job_concepts = repository.approved_skill_concepts("job", job_skills)
        job_evidence = _first_evidence(job_skills, lambda s: [
            job_concepts[s.id][1] if s.id in job_concepts else None, s.normalized_text])
        groups = _job_groups([service._item(s, job_concepts.get(s.id), s.requirement_type) for s in job_skills
                              if s.skill_type in JOB_ASSESSED_TYPES])
        names = {group.label: group.names for group in groups}
        rows.extend(rows_for_job(name, item["rank"], job, item, job_evidence, cv_evidence, names))
    db.rollback()

    out_dir.mkdir(parents=True, exist_ok=True)
    with path.open("x", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    return {"file": str(path), "jobs": len(recommendations["results"]), "rows": len(rows),
            "by_item_type": dict(Counter(row["item_type"] for row in rows))}


def _wilson(k: int, n: int, z: float = 1.96) -> list[float] | None:
    if not n:
        return None
    p = k / n
    centre, half = p + z * z / (2 * n), z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return [round((centre - half) / (1 + z * z / n), 3), round((centre + half) / (1 + z * z / n), 3)]


def _rate(counts: Counter, good: str, bad: str) -> dict:
    judged = counts[good] + counts[bad]
    return {good: counts[good], bad: counts[bad], "judged": judged,
            "rate": round(counts[good] / judged, 4) if judged else None, "ci95": _wilson(counts[good], judged)}


def score(paths: list[Path]) -> dict:
    """Precision per item type and usefulness of related items."""
    verdicts: dict[str, Counter] = defaultdict(Counter)
    by_requirement: dict[str, Counter] = defaultdict(Counter)
    usefulness: Counter = Counter()
    invalid, unjudged, accounts, jobs = [], Counter(), set(), set()
    for path in paths:
        with path.open(newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle)
            if set(COLUMNS) - set(reader.fieldnames or []):
                raise StudyError(f"{path} is not an explanation-study file (missing columns).")
            for line, row in enumerate(reader, start=2):
                where = f"{path.name} line {line}"
                if None in row or any(value is None for value in row.values()):
                    invalid.append(f"{where}: wrong number of columns")
                    continue
                kind = row["item_type"]
                verdict = row["verdict"].strip().casefold()
                useful = row["usefulness"].strip().casefold()
                if kind not in ITEM_TYPES:
                    invalid.append(f"{where}: item_type={row['item_type']!r}")
                    continue
                if verdict and verdict not in VERDICTS:
                    invalid.append(f"{where}: verdict={row['verdict']!r}")
                if useful and (kind != "related" or useful not in USEFULNESS):
                    invalid.append(f"{where}: usefulness={row['usefulness']!r} on a {kind} item")
                accounts.add(row["account"])
                jobs.add((row["account"], row["job_id"]))
                if not verdict:
                    unjudged[kind] += 1
                elif verdict in VERDICTS:
                    verdicts[kind][verdict] += 1
                    by_requirement[f"{kind}/{row['requirement']}"][verdict] += 1
                if kind == "related" and useful in USEFULNESS:
                    usefulness[useful] += 1
    if invalid:
        raise StudyError("Invalid rows: " + "; ".join(invalid[:20]))
    return {
        "files": len(paths), "accounts": len(accounts), "jobs": len(jobs),
        "precision": {kind: _rate(verdicts[kind], "correct", "incorrect") for kind in ITEM_TYPES},
        "precision_by_requirement": {key: _rate(counts, "correct", "incorrect")
                                     for key, counts in sorted(by_requirement.items())},
        "related_usefulness": _rate(usefulness, "useful", "misleading"),
        "unjudged_rows": {kind: unjudged[kind] for kind in ITEM_TYPES if unjudged[kind]},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.evaluation.explanation_study")
    commands = parser.add_subparsers(dest="command", required=True)
    out = commands.add_parser("export", help="Read-only: write the top jobs' shown items for one account.")
    out.add_argument("--account", required=True, help="E-mail of a synthetic or consenting candidate account.")
    out.add_argument("--name", help="File name without .csv (default: the e-mail's local part).")
    out.add_argument("--out", type=Path, help="Directory (default: evaluation/local/explanation-study-<date>).")
    out.add_argument("--top", type=int, default=TOP_JOBS)
    scored = commands.add_parser("score", help="Precision per item type from judged files.")
    scored.add_argument("files", type=Path, nargs="+")
    args = parser.parse_args(argv)
    try:
        if args.command == "export":
            from app.db.session import SessionLocal
            from app.retrieval.auto_reindex import DISABLED_KEY

            with SessionLocal(info={DISABLED_KEY: True}) as db:
                result = export(db, args.account, args.out or default_out_dir(), args.name, args.top)
        else:
            result = score(args.files)
    except StudyError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
