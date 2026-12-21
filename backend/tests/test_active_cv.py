"""Active CV: the matching profile uses one CV plus everything added by hand (supersedes D041)."""
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import select

from app.db.models import CandidateProfile, CvDocument, User
from app.repositories.document_repository import DocumentRepository
from app.repositories.retrieval_repository import RetrievalRepository
from app.repositories.work_entry_repository import WorkEntryRepository
from tests.test_auto_reindex import embedder, paste_cv, profile_vector, register, review_all  # noqa: F401

PYTHON_CV = "Skills\nPython\nFastAPI\n\nLanguages\nEnglish"
DOCKER_CV = "Skills\nDocker\nKubernetes\n\nLanguages\nGerman"


def _profile(db_session, email: str) -> CandidateProfile:
    db_session.expire_all()
    user = db_session.scalar(select(User).where(User.email == email))
    return db_session.scalar(select(CandidateProfile).where(CandidateProfile.user_id == user.id))


def _matchable(db_session, email: str) -> set[str]:
    profile = _profile(db_session, email)
    return {skill.normalized_text for skill in DocumentRepository(db_session).list_matchable_candidate_skills(profile.id)}


def _two_cvs(client, email: str):
    headers, _ = register(client, email)
    first = paste_cv(client, headers, PYTHON_CV)
    review_all(client, headers, first, "approved")
    second = paste_cv(client, headers, DOCKER_CV)
    review_all(client, headers, second, "approved")
    return headers, first, second


def _active_flags(client, headers) -> dict[str, bool]:
    return {cv["id"]: cv["is_active"] for cv in client.get("/cvs", headers=headers).json()}


def test_new_upload_becomes_active_and_only_its_skills_are_matched(client, db_session):
    headers, first, second = _two_cvs(client, "upload@example.com")
    assert _active_flags(client, headers) == {first: False, second: True}
    skills = _matchable(db_session, "upload@example.com")
    assert {"docker", "kubernetes"} <= skills and not {"python", "fastapi"} & skills

    summary = client.get("/candidates/me/matching-profile", headers=headers).json()
    assert summary["active_cv_id"] == second
    assert {cv["id"]: cv["is_active"] for cv in summary["cvs"]} == {first: False, second: True}


def test_switching_changes_skills_languages_and_work_entries(client, db_session):
    headers, first, second = _two_cvs(client, "switch@example.com")
    manual = client.post("/candidates/me/manual-skills", headers=headers, json={"label": "Leadership"})
    assert manual.status_code == 201
    entry = {"title": "Engineer", "start_month": "2019-01", "end_month": "2021-12", "source": "cv_detected"}
    from_first = client.post("/candidates/me/work-entries", headers=headers,
                             json={**entry, "source_cv_id": first}).json()
    typed = client.post("/candidates/me/work-entries", headers=headers,
                        json={**entry, "title": "Analyst", "source": "manual"}).json()

    def used() -> dict[str, bool]:
        return {e["id"]: e["used_for_matching"] for e in client.get("/candidates/me/work-entries", headers=headers).json()}

    def languages() -> set[str]:
        return {item["name"] for item in client.get("/candidates/me/languages", headers=headers).json()}

    assert used() == {from_first["id"]: False, typed["id"]: True}
    assert languages() == {"german"}

    response = client.put(f"/cvs/{first}/active", headers=headers)
    assert response.status_code == 200 and response.json()["is_active"] is True
    assert _active_flags(client, headers) == {first: True, second: False}
    skills = _matchable(db_session, "switch@example.com")
    assert {"python", "fastapi", "leadership"} <= skills and not {"docker", "kubernetes"} & skills
    assert used() == {from_first["id"]: True, typed["id"]: True}
    assert languages() == {"english"}
    profile = _profile(db_session, "switch@example.com")
    active = DocumentRepository(db_session).active_cv_id(profile.id)
    assert {e.id for e in WorkEntryRepository(db_session).list_matching_entries(profile.id, active)} == {
        UUID(from_first["id"]), UUID(typed["id"])}
    # Nothing is deleted: the inactive CV and its skills stay.
    assert len(client.get(f"/cvs/{second}/extracted-skills", headers=headers).json()) >= 2


def test_switching_re_embeds_the_profile(client, db_session, embedder):
    headers, first, second = _two_cvs(client, "embed@example.com")
    before = profile_vector(db_session, "embed@example.com")
    assert before.status == "ready"
    before_hash, calls = before.source_hash, embedder.calls

    assert client.put(f"/cvs/{first}/active", headers=headers).status_code == 200
    after = profile_vector(db_session, "embed@example.com")
    assert after.status == "ready" and after.source_hash != before_hash and embedder.calls == calls + 1
    profile = _profile(db_session, "embed@example.com")
    assert after.source_hash == RetrievalRepository(db_session).profile_input(profile.id).source_hash

    # Choosing the CV that is already active changes nothing.
    assert client.put(f"/cvs/{first}/active", headers=headers).status_code == 200
    assert embedder.calls == calls + 1


def test_deleting_the_active_cv_activates_the_newest_remaining(client, db_session):
    headers, _ = register(client, "delete@example.com")
    cvs = [paste_cv(client, headers, text) for text in (PYTHON_CV, DOCKER_CV, "Skills\nSQL")]
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for offset, cv_id in enumerate(cvs):  # distinct upload times: oldest first
        db_session.get(CvDocument, UUID(cv_id)).created_at = base + timedelta(days=offset)
    db_session.commit()
    assert client.put(f"/cvs/{cvs[1]}/active", headers=headers).status_code == 200

    assert client.delete(f"/cvs/{cvs[0]}", headers=headers).status_code == 204  # not active: unchanged
    assert _active_flags(client, headers) == {cvs[1]: True, cvs[2]: False}
    assert client.delete(f"/cvs/{cvs[1]}", headers=headers).status_code == 204
    assert _active_flags(client, headers) == {cvs[2]: True}
    assert client.delete(f"/cvs/{cvs[2]}", headers=headers).status_code == 204
    assert _profile(db_session, "delete@example.com").active_cv_id is None
    assert client.get("/candidates/me/matching-profile", headers=headers).json()["active_cv_id"] is None


def test_default_is_the_most_recent_cv_when_none_is_stored(client, db_session):
    headers, _ = register(client, "default@example.com")
    older, newer = paste_cv(client, headers, PYTHON_CV), paste_cv(client, headers, DOCKER_CV)
    profile = _profile(db_session, "default@example.com")  # expires the session: load it before changing rows
    db_session.get(CvDocument, UUID(older)).created_at = datetime(2025, 1, 1, tzinfo=timezone.utc)
    db_session.get(CvDocument, UUID(newer)).created_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    profile.active_cv_id = None  # e.g. a profile from before the column existed
    db_session.commit()
    assert DocumentRepository(db_session).active_cv_id(profile.id) == UUID(newer)
    assert _active_flags(client, headers) == {older: False, newer: True}


def test_cv_ownership_is_checked(client, db_session):
    headers, first, _ = _two_cvs(client, "owner@example.com")
    other, _ = register(client, "other@example.com")
    assert client.put(f"/cvs/{first}/active", headers=other).status_code == 404

