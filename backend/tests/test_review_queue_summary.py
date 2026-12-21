"""Taxonomy review queue: read-only summary, frozen evaluation suggestions, evaluation profile tagging."""
import json
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.db.models import CandidateProfile, CvDocument, ExtractedCandidateTerm, TaxonomyLinkCandidate, User
from app.db.models.taxonomy import TaxonomyReviewEvent
from app.job_sources.evaluation import evaluation_user_ids, mark_evaluation_profiles
from app.repositories.taxonomy_repository import TaxonomyRepository, confidence_band
from tests.test_review_queue_scope import _job_term
from tests.test_taxonomy import grant_researcher, register


def _cv_term(db, text, evaluation=False):
    user = User(email=f"{uuid4().hex}@example.com", full_name="Synthetic", hashed_password="x")
    db.add(user)
    db.flush()
    profile = CandidateProfile(user_id=user.id, source="evaluation" if evaluation else "candidate")
    db.add(profile)
    db.flush()
    cv = CvDocument(candidate_profile_id=profile.id, original_filename="cv.txt", content_type="text/plain",
                    source="paste", status="processed")
    db.add(cv)
    db.flush()
    term = ExtractedCandidateTerm(cv_document_id=cv.id, raw_text=text, normalized_text=text.lower(), term_type="skill",
                                  extraction_method="dictionary@v2")
    db.add(term)
    db.flush()
    return term.id, cv.id


@pytest.fixture()
def queue(client, db_session):
    headers = {"Authorization": f"Bearer {register(client)}"}
    grant_researcher(db_session)
    assert client.post("/taxonomy/import/sample", headers=headers).status_code == 200
    repository = TaxonomyRepository(db_session)
    concepts = repository.active_concepts()
    cv_term, _ = _cv_term(db_session, "Cv skill")
    eval_cv_term, eval_cv = _cv_term(db_session, "Eval profile skill", evaluation=True)
    rows = {
        "Cv skill": ("candidate", cv_term, [("fuzzy", 0.82), ("fuzzy", 0.6)]),
        "Eval profile skill": ("candidate", eval_cv_term, [("exact_preferred", 1.0)]),
        "Manual skill": ("job", _job_term(db_session, "manual", "Manual skill"), [("exact_alternative", 0.98)]),
        "Evaluation skill": ("job", _job_term(db_session, "evaluation", "Evaluation skill"), [("fuzzy", 0.91)]),
        "Live skill": ("job", _job_term(db_session, "arbeitnow", "Live skill"), [("fuzzy", 0.75)]),
    }
    ids = {}
    for text, (term_source, term_id, suggestions) in rows.items():
        for rank, (method, confidence) in enumerate(suggestions, start=1):
            candidate = repository.add_link_candidate(
                term_source=term_source, extracted_term_id=term_id, raw_text=text, normalized_text=text.lower(),
                concept_id=concepts[rank].id, match_method=method, confidence_score=confidence, rank=rank,
                review_status="pending")
            ids[(text, rank)] = candidate.id
    db_session.commit()
    return headers, ids, rows, eval_cv


def test_summary_counts_pending_by_source_type_and_band(client, db_session, queue):
    headers, ids, _, _ = queue
    before = db_session.scalar(select(func.count()).select_from(TaxonomyLinkCandidate))
    body = client.get("/taxonomy/reviews/summary", headers=headers).json()
    by_source = {row["source"]: row for row in body["by_source"]}
    assert [row["source"] for row in body["by_source"]] == [
        "candidate_cvs", "manual_jobs", "live_jobs", "evaluation_jobs", "evaluation_profiles"]
    assert {key: (row["terms"], row["suggestions"], row["frozen"], row["scope"]) for key, row in by_source.items()} == {
        "candidate_cvs": (1, 2, False, "default"), "manual_jobs": (1, 1, False, "default"),
        "live_jobs": (1, 1, False, "live"), "evaluation_jobs": (1, 1, True, "evaluation"),
        "evaluation_profiles": (1, 1, True, "evaluation")}
    cells = {(row["match_method"], row["band"]): row["suggestions"] for row in body["by_type_band"]}
    assert cells == {("fuzzy", "0.80-0.90"): 1, ("fuzzy", "<0.70"): 1, ("exact_preferred", "0.95+"): 1,
                     ("exact_alternative", "0.95+"): 1, ("fuzzy", "0.90-0.95"): 1, ("fuzzy", "0.70-0.80"): 1}
    assert [band["band"] for band in body["bands"]] == ["0.95+", "0.90-0.95", "0.80-0.90", "0.70-0.80", "<0.70"]
    assert all(band["approval_rate"] is None for band in body["bands"])  # no human decisions yet
    # Read-only.
    assert db_session.scalar(select(func.count()).select_from(TaxonomyLinkCandidate)) == before
    assert db_session.scalar(select(func.count()).select_from(TaxonomyReviewEvent)) == 0


def test_approval_rate_per_band_from_human_decisions(client, db_session, queue):
    headers, ids, _, _ = queue
    approve = client.put(f"/taxonomy/link/{ids[('Cv skill', 1)]}/approve", headers=headers, json={"status": "approved"})
    assert approve.status_code == 200
    assert client.put(f"/taxonomy/link/{ids[('Manual skill', 1)]}/approve", headers=headers,
                      json={"status": "rejected"}).status_code == 200
    bands = {band["band"]: band for band in client.get("/taxonomy/reviews/summary", headers=headers).json()["bands"]}
    assert (bands["0.80-0.90"]["approved"], bands["0.80-0.90"]["rejected"], bands["0.80-0.90"]["approval_rate"]) == (1, 0, 1.0)
    assert (bands["0.95+"]["approved"], bands["0.95+"]["rejected"], bands["0.95+"]["approval_rate"]) == (0, 1, 0.0)
    # The Cv skill term now has a selection, so its suggestions are no longer pending.
    by_source = {row["source"]: row for row in client.get("/taxonomy/reviews/summary", headers=headers).json()["by_source"]}
    assert by_source["candidate_cvs"]["terms"] == 0


def test_evaluation_suggestions_are_frozen_in_ui_and_api(client, db_session, queue):
    headers, ids, rows, eval_cv = queue
    body = client.get("/taxonomy/reviews?state=pending&scope=all", headers=headers).json()
    assert {item["raw_text"]: item["frozen"] for item in body["items"]} == {
        "Cv skill": False, "Manual skill": False, "Live skill": False,
        "Evaluation skill": True, "Eval profile skill": True}
    for text in ("Evaluation skill", "Eval profile skill"):
        for status in ("approved", "rejected"):
            response = client.put(f"/taxonomy/link/{ids[(text, 1)]}/approve", headers=headers, json={"status": status})
            assert response.status_code == 403 and "Frozen for evaluation" in response.json()["detail"]
    # Re-linking an evaluation document is refused too.
    evaluation_job = db_session.scalar(select(TaxonomyLinkCandidate).where(
        TaxonomyLinkCandidate.id == ids[("Evaluation skill", 1)]))
    from app.db.models import ExtractedJobTerm
    job_id = db_session.get(ExtractedJobTerm, evaluation_job.extracted_term_id).job_id
    assert client.post("/taxonomy/link", headers=headers,
                       json={"term_source": "job", "document_id": str(job_id)}).status_code == 403
    assert client.post("/taxonomy/link", headers=headers,
                       json={"term_source": "candidate", "document_id": str(eval_cv)}).status_code == 403
    # Nothing changed.
    assert {c.review_status for c in db_session.scalars(select(TaxonomyLinkCandidate))} == {"pending"}
    assert db_session.scalar(select(func.count()).select_from(TaxonomyReviewEvent)) == 0


def test_confidence_bands_are_half_open():
    assert [confidence_band(v) for v in (1.0, 0.95, 0.9499, 0.9, 0.8, 0.7, 0.6999, 0.0)] == [
        "0.95+", "0.95+", "0.90-0.95", "0.90-0.95", "0.80-0.90", "0.70-0.80", "<0.70", "<0.70"]


def test_mark_evaluation_profiles_tags_only_mapped_users(db_session, tmp_path):
    users = []
    for index in range(3):
        user = User(email=f"eval{index}@example.com", full_name="Synthetic", hashed_password="x")
        db_session.add(user)
        db_session.flush()
        db_session.add(CandidateProfile(user_id=user.id))
        users.append(user.id)
    db_session.flush()
    mapping = tmp_path / "database-mapping.json"
    mapping.write_text(json.dumps({"candidates": {"a": str(users[0]), "b": str(users[1])}, "jobs": {}}))
    assert evaluation_user_ids(mapping) == {users[0], users[1]}
    with pytest.raises(ValueError):
        mark_evaluation_profiles(db_session, {users[0]})  # expected 8 by default
    assert mark_evaluation_profiles(db_session, {users[0], users[1]}, expected=2) == {
        "evaluation_profiles": 2, "newly_tagged": 2, "untagged": 0}
    sources = {p.user_id: p.source for p in db_session.scalars(select(CandidateProfile))}
    assert sources == {users[0]: "evaluation", users[1]: "evaluation", users[2]: "candidate"}
    # Re-tagging another set moves the tag.
    assert mark_evaluation_profiles(db_session, {users[2]}, expected=1)["untagged"] == 2
