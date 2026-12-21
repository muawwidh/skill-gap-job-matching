from types import SimpleNamespace
import os
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.models import (CandidateProfile, CandidateProfileEmbedding,
                           Job, JobEmbedding, JobSkill, User)
from app.services.retrieval_service import RetrievalService
from test_retrieval import FakeEmbedder
from test_taxonomy_postgres import seed_0005


@pytest.fixture
def pg_retrieval(monkeypatch):
    url_text = os.environ.get("TEST_DATABASE_URL")
    if not url_text:
        pytest.skip("UNVERIFIED: isolated PostgreSQL test URL is not set")
    url = make_url(url_text)
    if url.database != "skillgap_verify":
        pytest.fail("Only an isolated verification database may be used")
    schema = "retrieval_" + uuid4().hex
    admin = create_engine(url)
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    scoped = url.update_query_dict({"options": f"-csearch_path={schema}"})
    engine = create_engine(scoped)
    monkeypatch.setattr(settings, "DATABASE_URL", scoped.render_as_string(hide_password=False))
    config = Config("alembic.ini")
    try:
        command.upgrade(config, "0005_taxonomy_integration")
        with engine.begin() as connection:
            seed_0005(connection)
        command.upgrade(config, "0007_taxonomy_review_audit")
        with Session(engine) as db:
            user = db.scalars(select(User).order_by(User.email)).first()
            # candidate_profiles is at its 0007 shape (no active_cv_id), so SQL.
            profile = SimpleNamespace(id=uuid4())
            db.execute(text("INSERT INTO candidate_profiles (id, user_id, headline, summary, consent_to_process_cv, "
                            "status, source) VALUES (:id, :u, '', '', true, 'active', 'candidate')"),
                       {"id": profile.id, "u": user.id})
            # The jobs table is at its 0007 shape here, so the job and a legacy match row use SQL.
            job_id = uuid4()
            db.execute(text("INSERT INTO jobs (id, title, company, location, employment_type, description, "
                            "cleaned_description, status, source, error_message) VALUES (:id, 'Python Engineer', "
                            "'Example', 'Vilnius', 'full time', 'Build Python APIs', 'Build Python APIs', "
                            "'processed', 'manual', '')"), {"id": job_id})
            # candidate_skills is also at its 0007 shape (no proficiency_level), so SQL as well.
            db.execute(text("INSERT INTO candidate_skills (id, candidate_profile_id, raw_text, normalized_text, "
                            "skill_type, evidence_sentence, confidence_score, review_status, source) VALUES "
                            "(:id, :p, 'Python', 'python', 'skill', '', 0, 'approved', 'manual_review')"),
                       {"id": uuid4(), "p": profile.id})
            db.execute(text("INSERT INTO job_skills (id, job_id, raw_text, normalized_text, skill_type, "
                            "requirement_type, evidence_sentence, confidence_score, review_status, source) VALUES "
                            "(:id, :job, 'Python', 'python', 'skill', 'required', '', 0, 'pending', 'manual_review')"),
                       {"id": uuid4(), "job": job_id})
            db.execute(text("INSERT INTO candidate_job_matches (id, candidate_profile_id, job_id, score, "
                            "matched_required, matched_preferred, missing_required, missing_preferred, "
                            "candidate_skill_count, job_skill_count, explanation) VALUES (:id, :p, :j, 77, "
                            "'[]', '[]', '[]', '[]', 1, 1, 'Preexisting score')"),
                       {"id": uuid4(), "p": profile.id, "j": job_id})
            db.commit()
            profile_id, user_id = profile.id, user.id
        command.upgrade(config, "0008_dense_retrieval")
        with engine.connect() as connection:
            assert connection.scalar(text("select score from candidate_job_matches")) == 77
        command.upgrade(config, "head")
        yield engine, config, profile_id, job_id, user_id
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def test_populated_upgrade_extension_dimension_downgrade_reupgrade(pg_retrieval):
    engine, config, profile_id, job_id, user_id = pg_retrieval
    with engine.connect() as connection:
        assert connection.scalar(text("select version_num from alembic_version")) == "0016_taxonomy_rejected_pairs"
        assert connection.scalar(text("select extversion from pg_extension where extname='vector'"))
        assert connection.scalar(text("select format_type(a.atttypid,a.atttypmod) from pg_attribute a "
            "where a.attrelid='job_embeddings'::regclass and a.attname='embedding'")) == "vector(384)"
        assert connection.scalar(text("select count(*) from taxonomy_concepts")) == 3
        assert connection.scalar(text("select count(*) from approved_taxonomy_links")) == 2
        # 0009: the unused match table is dropped; existing jobs keep source=manual.
        assert connection.scalar(text("select to_regclass('candidate_job_matches')")) is None
        assert connection.scalar(text("select source from jobs")) == "manual"
    command.downgrade(config, "0008_dense_retrieval")
    with engine.connect() as connection:
        assert connection.scalar(text("select count(*) from candidate_job_matches")) == 0
        assert connection.scalar(text("select count(*) from jobs")) == 1
    command.downgrade(config, "0007_taxonomy_review_audit")
    with engine.connect() as connection:
        assert connection.scalar(text("select count(*) from candidate_skills")) == 1
        assert connection.scalar(text("select to_regclass('job_embeddings')")) is None
    command.upgrade(config, "head")
    with engine.connect() as connection:
        assert connection.scalar(text("select count(*) from jobs")) == 1


def test_fresh_session_cosine_tie_filters_uniqueness_cascade_and_retry(pg_retrieval):
    engine, _, profile_id, job_id, user_id = pg_retrieval
    fake = FakeEmbedder()
    with Session(engine) as db:
        service = RetrievalService(db)
        assert service.index_profile(profile_id, fake).outcome == "indexed"
        assert service.index_job(job_id, fake).outcome == "indexed"
        other = Job(title="Python Developer", company="Other", location="", description="Python",
                    cleaned_description="Python", status="processed")
        archived = Job(title="Python Archived", company="Other", location="", description="Python",
                       cleaned_description="Python", status="archived")
        db.add_all([other, archived])
        db.flush()
        assert service.index_job(other.id, fake).outcome == "indexed"
        assert service.index_job(archived.id, fake).outcome == "not_ready"
        other_id = other.id
        archived_id = archived.id
        db.commit()
    with Session(engine) as fresh:
        user = fresh.get(User, user_id)
        matches = RetrievalService(fresh).jobs_for_user(user, 20)
        assert [item["job_id"] for item in matches] == sorted([job_id, other_id])
        assert all(item["retrieval_similarity"] > 0 for item in matches)
        assert all(item["rank"] == index + 1 for index, item in enumerate(matches))
        assert not fresh.scalars(select(JobEmbedding).where(JobEmbedding.job_id == archived_id)).all()
        assert RetrievalService(fresh).index_profile(profile_id, fake).outcome == "unchanged"
        assert len(fake.texts) == 3
        from app.retrieval.representation import MODEL_ID, MODEL_REVISION, TEMPLATE_VERSION
        extra = JobEmbedding(job_id=job_id, embedding=[0.0, 1.0] + [0.0] * 382,
            model_id=MODEL_ID, model_revision="different-revision", template_version=TEMPLATE_VERSION,
            source_hash=matches[0]["job_input_hash"], taxonomy_fingerprint="x" * 64, status="ready")
        wrong_model = JobEmbedding(job_id=job_id, embedding=[0.0, 1.0] + [0.0] * 382,
            model_id="other/model", model_revision=MODEL_REVISION, template_version=TEMPLATE_VERSION,
            source_hash=matches[0]["job_input_hash"], taxonomy_fingerprint="x" * 64, status="ready")
        wrong_template = JobEmbedding(job_id=job_id, embedding=[0.0, 1.0] + [0.0] * 382,
            model_id=MODEL_ID, model_revision=MODEL_REVISION, template_version="other-template",
            source_hash=matches[0]["job_input_hash"], taxonomy_fingerprint="x" * 64, status="ready")
        fresh.add_all([extra, wrong_model, wrong_template])
        fresh.commit()
        assert len(RetrievalService(fresh).jobs_for_user(user, 20)) == 2
        selected = fresh.scalar(select(JobEmbedding).where(JobEmbedding.job_id == job_id,
            JobEmbedding.model_id == MODEL_ID, JobEmbedding.model_revision == MODEL_REVISION,
            JobEmbedding.template_version == TEMPLATE_VERSION))
        selected.status = "stale"
        fresh.commit()
        assert [row["job_id"] for row in RetrievalService(fresh).jobs_for_user(user, 20)] == [other_id]
        selected.status = "ready"
        fresh.commit()
        duplicate = JobEmbedding(job_id=job_id, embedding=[1.0] + [0.0] * 383,
            model_id=matches[0]["model_id"], model_revision=matches[0]["model_revision"],
            template_version=matches[0]["template_version"], source_hash="x" * 64,
            taxonomy_fingerprint="x" * 64, status="ready")
        fresh.add(duplicate)
        with pytest.raises(IntegrityError):
            fresh.flush()
        fresh.rollback()
    with Session(engine) as fresh:
        query = fresh.scalar(select(CandidateProfileEmbedding))
        query.status = "stale"
        fresh.commit()
    with Session(engine) as fresh:
        assert RetrievalService(fresh).index_profile(profile_id, fake).outcome == "indexed"
        fresh.commit()
    with Session(engine) as fresh:
        fresh.delete(fresh.get(Job, job_id))
        fresh.commit()
    with Session(engine) as fresh:
        assert fresh.scalar(select(JobEmbedding).where(JobEmbedding.job_id == job_id)) is None


def test_v1_v2_persist_separately_and_query_rejects_template_mismatch(pg_retrieval):
    from app.retrieval.representation import TEMPLATE_V1, TEMPLATE_V2
    engine, _, profile_id, job_id, user_id = pg_retrieval
    fake = FakeEmbedder()
    with Session(engine) as db:
        for template in (TEMPLATE_V1, TEMPLATE_V2):
            service = RetrievalService(db, template)
            assert service.index_profile(profile_id, fake).outcome == "indexed"
            assert service.index_job(job_id, fake).outcome == "indexed"
        db.commit()
    with Session(engine) as fresh:
        profiles = list(fresh.scalars(select(CandidateProfileEmbedding)))
        jobs = list(fresh.scalars(select(JobEmbedding)))
        assert len(profiles) == len(jobs) == 2
        assert {r.template_version for r in jobs} == {TEMPLATE_V1, TEMPLATE_V2}
        assert len({r.source_hash for r in profiles}) == 2
        user = fresh.get(User, user_id)
        for template in (TEMPLATE_V1, TEMPLATE_V2):
            service = RetrievalService(fresh, template)
            results = service.jobs_for_user(user, 20)
            assert len(results) == 1 and results[0]["template_version"] == template
        v1_query = next(p for p in profiles if p.template_version == TEMPLATE_V1)
        with pytest.raises(ValueError, match="template"):
            RetrievalService(fresh, TEMPLATE_V2).repository.exact_jobs(v1_query, 20)


def test_invalidation_stales_all_coexisting_template_versions(pg_retrieval):
    from app.retrieval.representation import MODEL_ID, MODEL_REVISION, TEMPLATE_V1, TEMPLATE_V2
    from app.repositories.retrieval_repository import RetrievalRepository
    engine, _, profile_id, job_id, _ = pg_retrieval
    with Session(engine) as db:
        for template in (TEMPLATE_V1, TEMPLATE_V2):
            common = dict(embedding=[1.0] + [0.0] * 383, model_id=MODEL_ID, model_revision=MODEL_REVISION,
                          template_version=template, source_hash="a" * 64, taxonomy_fingerprint="b" * 64, status="ready")
            db.add(JobEmbedding(job_id=job_id, **common))
            db.add(CandidateProfileEmbedding(candidate_profile_id=profile_id, **common))
        db.commit()
    with Session(engine) as fresh:
        repository = RetrievalRepository(fresh, TEMPLATE_V2)
        repository.invalidate_job(job_id)
        repository.invalidate_profile(profile_id)
        fresh.commit()
    with Session(engine) as fresh:
        for cls in (JobEmbedding, CandidateProfileEmbedding):
            rows = list(fresh.scalars(select(cls)))
            assert len(rows) == 2 and {r.template_version for r in rows} == {TEMPLATE_V1, TEMPLATE_V2}
            assert all(r.status == "stale" for r in rows)
            assert all(r.source_hash == "a" * 64 and r.taxonomy_fingerprint == "b" * 64 for r in rows)
            assert all(list(r.embedding) == [1.0] + [0.0] * 383 for r in rows)


def test_source_filters_keep_evaluation_runs_and_candidate_view_apart(pg_retrieval):
    """Exact search restricted to source=evaluation, or without it."""
    engine, _, profile_id, job_id, user_id = pg_retrieval
    fake = FakeEmbedder()
    with Session(engine) as db:
        db.get(Job, job_id).source = "evaluation"
        live = Job(title="Live Python Engineer", company="Example", description="Build Python APIs",
                   cleaned_description="Build Python APIs", status="processed", source="arbeitnow",
                   external_id="live-1")
        db.add(live)
        db.flush()
        db.add(JobSkill(job_id=live.id, raw_text="Python", normalized_text="python", requirement_type="required",
                        review_status="pending", source="manual_review"))
        db.commit()
        service = RetrievalService(db)
        assert service.index_profile(profile_id, fake).outcome == "indexed"
        for owner in (job_id, live.id):
            assert service.index_job(owner, fake).outcome == "indexed"
        db.commit()
        live_id = live.id
    with Session(engine) as fresh:
        service = RetrievalService(fresh)
        user = fresh.get(User, user_id)
        assert {row["job_id"] for row in service.jobs_for_user(user, 20)} == {job_id, live_id}
        assert [row["job_id"] for row in service.jobs_for_user(user, 20, sources={"evaluation"})] == [job_id]
        assert [row["job_id"] for row in service.jobs_for_user(user, 20, exclude_sources={"evaluation"})] == [live_id]
        assert service.fresh_job_ids(exclude_sources={"evaluation"}) == {live_id}
