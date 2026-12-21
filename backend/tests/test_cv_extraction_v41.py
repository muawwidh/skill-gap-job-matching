"""CV extraction v4.1 (D065): job v4.1 vocabulary on CVs with CV-only guards; additive pending re-extraction."""
from uuid import UUID

import pytest
from sqlalchemy import func, select

from app.core.config import settings
from app.db.models import CandidateProfile, CandidateSkill, CvDocument, ExtractedCandidateTerm, User
from app.nlp.job_rules_v4 import ListVocabulary
from app.nlp.skill_extractor import (
    CV_EXTRACTION_V41, GUARD_CONTACT_LINE, GUARD_PROSE_VERB_PHRASE, GUARD_TITLE_CASE_CONTINUATION,
    EscoConceptLabels, EscoVocabulary, SkillExtractor)
from app.services import cv_reextraction
from app.services.section_detection_service import SectionDetectionService
from tests.test_auto_reindex import paste_cv, register, review_all

ESCO = [
    # (type, digital, labels)
    ("skill", False, ("analyse issues", "analyze issues")),
    ("skill", False, ("manage budgets",)),
    ("skill", False, ("use spreadsheets software", "Google Sheets")),
    ("knowledge", True, ("database",)),
    ("knowledge", True, ("ETL",)),
    ("knowledge", True, ("Android",)),
    ("knowledge", True, ("email",)),
    ("knowledge", False, ("labour legislation", "labor law")),
    ("knowledge", False, ("electrical engineering",)),
]


def extractor() -> SkillExtractor:
    concepts = [EscoConceptLabels(kind, "sector-specific", digital, labels) for kind, digital, labels in ESCO]
    esco = EscoVocabulary.from_concepts(concepts, "ESCO-test")
    built = SkillExtractor(esco_vocabulary=esco, cv_version=CV_EXTRACTION_V41)
    labels = [(label, kind, digital) for kind, digital, labels in ESCO for label in labels]
    built._list_vocabulary = ListVocabulary.build(built.dictionary_aliases(), labels, ["Figma", "Slack"])
    return built


def extract(text: str, built: SkillExtractor | None = None):
    built = built or extractor()
    built.cv_guard_removed = []
    terms = built.extract_from_sections(SectionDetectionService().detect(text), text, "candidate")
    return built, terms


def names(terms, tag=CV_EXTRACTION_V41) -> set[str]:
    return {t.normalized_text for t in terms if f"@{tag}" in t.extraction_method}


CV = """Summary
Analyst who can manage budgets and analyze issues across teams.

Experience
Prepared reports with Google Sheets and checked labor law requirements.
Data Entry & Database Management

Skills
- ETL Fundamentals
- Android Development
- Figma, Slack, Python
Email: someone@example.com

Education
BSc Electrical Engineering, database course
"""


def test_v41_adds_vocabulary_items_and_keeps_the_v2_items_unchanged():
    _, v41 = extract(CV)
    v2 = SkillExtractor().extract_from_sections(SectionDetectionService().detect(CV), CV, "candidate")
    old = [t for t in v41 if f"@{CV_EXTRACTION_V41}" not in t.extraction_method]
    assert old == v2  # every v2 item, with the same method, text and offsets
    assert names(v41) == {"manage budgets", "google sheets", "labor law", "etl", "android", "figma", "slack"}
    methods = {t.normalized_text: t.extraction_method.split("@")[0] for t in v41 if CV_EXTRACTION_V41 in t.extraction_method}
    assert methods["figma"] == methods["slack"] == "list_item" and methods["labor law"] == "esco_vocabulary"


def test_guards_and_their_log():
    built, terms = extract(CV)
    removed = {(t.normalized_text, guard) for t, guard in built.cv_guard_removed}
    assert removed == {("analyze issues", GUARD_PROSE_VERB_PHRASE), ("database", GUARD_TITLE_CASE_CONTINUATION),
                       ("email", GUARD_CONTACT_LINE)}
    # Guard a keeps specific verb phrases and non-verb skill labels; guard b keeps names ESCO writes in capitals.
    assert {"manage budgets", "google sheets", "etl", "android"} <= names(terms)


def test_nothing_from_education_sections_or_degree_lines():
    _, terms = extract(CV)
    assert "electrical engineering" not in names(terms)
    _, no_headings = extract("Graduated with a BSc in electrical engineering.\nWorked on database design.")
    assert names(no_headings) == {"database"}


def test_generic_verb_phrase_guard_applies_to_cvs_without_headings():
    built, terms = extract("Helped the team to analyze issues and manage budgets.")
    assert names(terms) == {"manage budgets"}
    assert [(t.normalized_text, g) for t, g in built.cv_guard_removed] == [("analyze issues", GUARD_PROSE_VERB_PHRASE)]
    # Outside prose (a skills list) the same label stays.
    _, listed = extract("Skills\nanalyze issues")
    assert "analyze issues" in names(listed)


def test_v2_setting_and_job_extraction_are_unaffected():
    plain = SkillExtractor()
    assert plain.cv_version == "v2"
    _, v41 = extract(CV)
    job_text = "Requirements\n- Python, Figma\n- labor law"
    built = extractor()
    from app.services.job_service import detect_job_segments

    for version in ("v3", "v4", "v4.1"):
        a = SkillExtractor(esco_vocabulary=built.esco_vocabulary, job_version=version,
                           list_vocabulary=built.list_vocabulary)
        b = SkillExtractor(esco_vocabulary=built.esco_vocabulary, job_version=version,
                           list_vocabulary=built.list_vocabulary, cv_version=CV_EXTRACTION_V41)
        segments = detect_job_segments(job_text, version)
        assert a.extract_from_sections(segments, job_text, "job") == b.extract_from_sections(segments, job_text, "job")
    with pytest.raises(ValueError):
        SkillExtractor(cv_version="v9")


def _profile(db, email):
    db.expire_all()
    user = db.scalar(select(User).where(User.email == email))
    return db.scalar(select(CandidateProfile).where(CandidateProfile.user_id == user.id))


def _counts(db):
    return tuple(db.scalar(select(func.count()).select_from(m)) for m in (ExtractedCandidateTerm, CandidateSkill))


@pytest.fixture()
def v2_uploads(monkeypatch):
    monkeypatch.setattr(settings, "CV_EXTRACTION_VERSION", "v2")


def test_plan_is_read_only_and_apply_adds_pending_items_only(client, db_session, v2_uploads):
    headers, _ = register(client, "cvx@example.com")
    cv_id = paste_cv(client, headers, "Skills\nPython\n- Figma\n\nExperience\nChecked labor law and Google Sheets.")
    review_all(client, headers, cv_id, "approved")
    profile = _profile(db_session, "cvx@example.com")
    # A rejected hand-added skill is never proposed again.
    db_session.add(CandidateSkill(candidate_profile_id=profile.id, raw_text="Google Sheets",
                                  normalized_text="google sheets", skill_type="skill", review_status="rejected",
                                  source="manual_review"))
    db_session.commit()
    before = {(s.id, s.review_status, s.normalized_text) for s in db_session.scalars(select(CandidateSkill))}
    counts = _counts(db_session)

    plans = cv_reextraction.plan(db_session, extractor())
    assert _counts(db_session) == counts
    (item,) = [p for p in plans if p.document.id == UUID(cv_id)]
    assert {t.normalized_text for t in item.new_terms} == {"figma", "labor law"}

    result = cv_reextraction.apply(db_session, plans)
    db_session.commit()
    assert result == {"added_items": 2, "profiles_changed": 1}
    after = list(db_session.scalars(select(CandidateSkill)))
    assert before <= {(s.id, s.review_status, s.normalized_text) for s in after}  # existing rows unchanged
    new = [s for s in after if (s.id, s.review_status, s.normalized_text) not in before]
    assert {(s.normalized_text, s.review_status) for s in new} == {("figma", "pending"), ("labor law", "pending")}
    # Pending items are not used for matching.
    from app.repositories.document_repository import DocumentRepository
    matchable = {s.normalized_text for s in DocumentRepository(db_session).list_matchable_candidate_skills(profile.id)}
    assert not {"figma", "labor law"} & matchable
    # Running again adds nothing.
    assert all(not p.new_terms for p in cv_reextraction.plan(db_session, extractor()))


def test_evaluation_profiles_are_skipped(client, db_session, v2_uploads):
    headers, _ = register(client, "frozen@example.com")
    paste_cv(client, headers, "Skills\n- Figma")
    profile = _profile(db_session, "frozen@example.com")
    profile.source = "evaluation"
    db_session.commit()
    assert all(p.document.candidate_profile_id != profile.id for p in cv_reextraction.plan(db_session, extractor()))


def test_new_uploads_follow_the_setting(client, db_session, monkeypatch):
    built = extractor()
    monkeypatch.setattr(cv_reextraction, "build_cv_extractor", lambda db, version=None: built)
    headers, _ = register(client, "upload41@example.com")
    cv_id = paste_cv(client, headers, "Skills\n- Figma\n- Python")
    methods = {s["normalized_text"]: s for s in client.get(f"/cvs/{cv_id}/extracted-skills", headers=headers).json()}
    assert {"figma", "python"} <= set(methods)
    assert all(s["review_status"] == "pending" for s in methods.values())


def test_build_cv_extractor_maps_the_setting(db_session, monkeypatch):
    monkeypatch.setattr(settings, "CV_EXTRACTION_VERSION", "v2")
    assert cv_reextraction.build_cv_extractor(db_session).cv_version == "v2"
    monkeypatch.setattr(settings, "CV_EXTRACTION_VERSION", "v4.1")
    assert cv_reextraction.build_cv_extractor(db_session).cv_version == CV_EXTRACTION_V41
