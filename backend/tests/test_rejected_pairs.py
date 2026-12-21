"""D066: a staff rejection applies to the term -> concept pair, not to one extracted term."""
from uuid import uuid4

from sqlalchemy import select

from app.db.models import (
    CandidateProfile, CvDocument, ExtractedCandidateTerm, ExtractedJobTerm, Job, TaxonomyRejectedPair, User,
)
from app.db.models.taxonomy import TaxonomyReviewEvent
from app.repositories.taxonomy_repository import TaxonomyRepository
from app.services import link_rules
from app.services.taxonomy_service import TaxonomyService
from app.taxonomy.concept_index import clear_concept_index_cache
from app.taxonomy.normalization import normalize_taxonomy_text

STATISTICS = "http://example.test/skill/statistics"
SQL = "http://example.test/skill/sql"


def _taxonomy(db):
    repo = TaxonomyRepository(db)
    source = repo.get_or_create_source("PAIR_TEST", "Pair Test", "", "")
    version = repo.replace_version(source, str(uuid4()), "", "test", "", True)

    def concept(external_id, preferred, *alternatives):
        return repo.add_concept(version.id, external_id, preferred, normalize_taxonomy_text(preferred), "", "skill",
                                "en", [(label, normalize_taxonomy_text(label)) for label in alternatives], {})

    concept(STATISTICS, "statistics", "data analysis")
    concept("http://example.test/skill/analytics", "data analytics")
    concept(SQL, "SQL")
    concept("http://example.test/skill/dbms", "database management systems", "SQL")
    db.commit()
    clear_concept_index_cache()


def _user(db):
    user = User(email=f"pair-{uuid4()}@example.com", full_name="Pair Tester", hashed_password="unused")
    db.add(user)
    db.flush()
    return user


def _cv_term(db, text, source="upload"):
    user = _user(db)
    profile = CandidateProfile(user_id=user.id, consent_to_process_cv=True, source=source)
    db.add(profile)
    db.flush()
    document = CvDocument(candidate_profile_id=profile.id, original_filename="cv.txt", content_type="text/plain",
                          source="paste", raw_text=text, cleaned_text=text)
    db.add(document)
    db.flush()
    term = ExtractedCandidateTerm(cv_document_id=document.id, raw_text=text, normalized_text=normalize_taxonomy_text(text),
                                  term_type="skill", source_section="skills", evidence_sentence=text,
                                  extraction_method="test", confidence_score=0.9, start_char=0, end_char=len(text))
    db.add(term)
    db.commit()
    return user, document, term


def _job_term(db, text, source):
    job = Job(title=f"{source} job", description=text, cleaned_description=text, status="processed", source=source,
              external_id=None if source in {"manual", "evaluation"} else f"{source}-{uuid4()}")
    db.add(job)
    db.flush()
    term = ExtractedJobTerm(job_id=job.id, raw_text=text, normalized_text=normalize_taxonomy_text(text),
                            term_type="skill", extraction_method="dictionary@v3")
    db.add(term)
    db.commit()
    return job, term


def _state(db, term_source, term_id):
    repo = TaxonomyRepository(db)
    db.expire_all()
    selected = repo.selected_link(term_source, term_id)
    return ({item.concept.external_id: item.review_status for item in repo.term_candidates(term_source, term_id)},
            selected.concept.external_id if selected else None)


def _link_cv(db, document):
    return TaxonomyService(db).link_document("candidate", document.id)


def _candidate(db, term_source, term_id, external_id):
    return next(item for item in TaxonomyRepository(db).term_candidates(term_source, term_id)
                if item.concept.external_id == external_id)


def test_rejection_persists_across_relink(db_session):
    _taxonomy(db_session)
    staff = _user(db_session)
    _, document, term = _cv_term(db_session, "Data analysis")
    assert _link_cv(db_session, document).links_auto_approved == 1
    assert _state(db_session, "candidate", term.id)[1] == STATISTICS

    TaxonomyService(db_session).review_link(_candidate(db_session, "candidate", term.id, STATISTICS).id,
                                            "rejected", None, staff)
    pair = db_session.scalar(select(TaxonomyRejectedPair))
    assert (pair.normalized_text, pair.concept_external_id, pair.origin) == ("data analysis", STATISTICS, "review")
    assert _state(db_session, "candidate", term.id) == ({STATISTICS: "rejected",
                                                         "http://example.test/skill/analytics": "pending"}, None)

    # Relinking deletes and recreates the suggestions; the rejected pair does not come back.
    run = _link_cv(db_session, document)
    assert run.links_auto_approved == 0
    suggestions, selected = _state(db_session, "candidate", term.id)
    assert STATISTICS not in suggestions and selected is None
    assert [item.rank for item in TaxonomyRepository(db_session).term_candidates("candidate", term.id)] == \
        list(range(1, len(suggestions) + 1))


def test_new_term_with_rejected_pair_is_not_auto_approved_or_suggested(db_session):
    _taxonomy(db_session)
    staff = _user(db_session)
    _, document, term = _cv_term(db_session, "data analysis")
    _link_cv(db_session, document)
    TaxonomyService(db_session).review_link(_candidate(db_session, "candidate", term.id, STATISTICS).id,
                                            "rejected", None, staff)

    _, other_document, other_term = _cv_term(db_session, "Data  Analysis")  # same normalized text
    assert _link_cv(db_session, other_document).links_auto_approved == 0
    suggestions, selected = _state(db_session, "candidate", other_term.id)
    assert STATISTICS not in suggestions and selected is None
    _, job_term = _job_term(db_session, "data analysis", "arbeitnow")
    TaxonomyService(db_session).link_document("job", job_term.job_id)
    assert STATISTICS not in _state(db_session, "job", job_term.id)[0]


def test_rejection_applies_to_other_occurrences_but_not_evaluation_items(db_session):
    _taxonomy(db_session)
    staff = _user(db_session)
    _, live_term = _job_term(db_session, "data analysis", "arbeitnow")
    _, evaluation_term = _job_term(db_session, "data analysis", "evaluation")
    _, _, evaluation_cv_term = _cv_term(db_session, "data analysis", source="evaluation")
    _, document, term = _cv_term(db_session, "data analysis")
    for job_term in (live_term, evaluation_term):
        TaxonomyService(db_session).link_document("job", job_term.job_id)
    _link_cv(db_session, db_session.get(CvDocument, evaluation_cv_term.cv_document_id))
    _link_cv(db_session, document)
    frozen_before = [_state(db_session, "job", evaluation_term.id), _state(db_session, "candidate", evaluation_cv_term.id)]
    assert all(selected == STATISTICS for _, selected in frozen_before)

    TaxonomyService(db_session).review_link(_candidate(db_session, "candidate", term.id, STATISTICS).id,
                                            "rejected", None, staff)
    # The live job's automatic link is removed; it falls back to name matching.
    assert _state(db_session, "job", live_term.id)[1] is None
    assert _state(db_session, "job", live_term.id)[0][STATISTICS] == "rejected"
    events = db_session.scalars(select(TaxonomyReviewEvent).where(
        TaxonomyReviewEvent.extracted_term_id == live_term.id)).all()
    assert [(event.action, event.reviewer_id) for event in events] == [(link_rules.RULE_ACTION, staff.id)]
    # Evaluation job and evaluation profile are unchanged.
    assert [_state(db_session, "job", evaluation_term.id),
            _state(db_session, "candidate", evaluation_cv_term.id)] == frozen_before
    assert link_rules.apply_all(db_session)["links_removed"] == 0
    assert [_state(db_session, "job", evaluation_term.id),
            _state(db_session, "candidate", evaluation_cv_term.id)] == frozen_before


def test_seed_excludes_sql_and_sql_still_auto_links(db_session):
    _taxonomy(db_session)
    staff = _user(db_session)
    # Two rejections made before D066: "SQL" -> SQL (an extraction error) and data analysis -> statistics.
    for text, external_id in (("SQL", SQL), ("data analysis", STATISTICS)):
        _, document, term = _cv_term(db_session, text)
        _link_cv(db_session, document)
        TaxonomyRepository(db_session).reject_candidate(_candidate(db_session, "candidate", term.id, external_id), staff.id)
    db_session.commit()
    _, live_term = _job_term(db_session, "data analysis", "arbeitnow")
    TaxonomyService(db_session).link_document("job", live_term.job_id)

    preview = link_rules.seed(db_session, {("sql", SQL)}, dry_run=True)
    assert preview["created"] == 0 and db_session.scalar(select(TaxonomyRejectedPair)) is None
    result = link_rules.seed(db_session, {("sql", SQL)})
    assert [(item["term"], item["concept_external_id"]) for item in result["pairs"]] == [("data analysis", STATISTICS)]
    assert [(item["term"], item["concept_external_id"]) for item in result["excluded"]] == [("sql", SQL)]
    assert result["created"] == 1
    assert link_rules.seed(db_session, {("sql", SQL)})["created"] == 0  # idempotent

    planned = link_rules.apply_all(db_session, dry_run=True)
    assert planned["links_removed"] == 1 and _state(db_session, "job", live_term.id)[1] == STATISTICS
    applied = link_rules.apply_all(db_session)
    db_session.commit()
    assert applied["links_removed"] == 1 and _state(db_session, "job", live_term.id)[1] is None

    # "sql" still links automatically to SQL (preferred label, unique top).
    _, document, sql_term = _cv_term(db_session, "sql")
    assert _link_cv(db_session, document).links_auto_approved == 1
    assert _state(db_session, "candidate", sql_term.id)[1] == SQL


def test_candidate_self_review_does_not_create_a_pair(db_session):
    _taxonomy(db_session)
    user, document, term = _cv_term(db_session, "data analysis")
    _link_cv(db_session, document)
    TaxonomyService(db_session).review_my_cv_link(user, document.id,
                                                  _candidate(db_session, "candidate", term.id, STATISTICS).id, "rejected")
    assert db_session.scalar(select(TaxonomyRejectedPair)) is None


def test_staff_approval_of_the_pair_withdraws_the_rule(db_session):
    _taxonomy(db_session)
    staff = _user(db_session)
    _, document, term = _cv_term(db_session, "data analysis")
    _link_cv(db_session, document)
    candidate_id = _candidate(db_session, "candidate", term.id, STATISTICS).id
    TaxonomyService(db_session).review_link(candidate_id, "rejected", None, staff)
    assert db_session.scalar(select(TaxonomyRejectedPair)) is not None
    TaxonomyService(db_session).review_link(candidate_id, "approved", None, staff)
    assert db_session.scalar(select(TaxonomyRejectedPair)) is None
    assert _state(db_session, "candidate", term.id)[1] == STATISTICS
