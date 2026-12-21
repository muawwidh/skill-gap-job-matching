import threading
from collections import OrderedDict
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.db.models import (ApprovedTaxonomyLink, CandidateProfileEmbedding, CandidateSkill,
                           ExtractedCandidateTerm, ExtractedJobTerm, Job, JobEmbedding, JobSkill)
from app.retrieval.representation import (MODEL_ID, MODEL_REVISION, TEMPLATE_V1, resolve_template,
    build_candidate_representation, build_job_representation, digest)
from app.retrieval.embedder import load_local_tokenizer
from app.retrieval import auto_reindex


# Building a representation runs the tokenizer about 300 times, and the Jobs page checks every
# retrieved job. The key is a digest of all inputs, so a cached result equals a rebuilt one.
_REPRESENTATION_CACHE_SIZE = 20_000
_representation_cache: OrderedDict[tuple, tuple[object, object]] = OrderedDict()
_representation_lock = threading.Lock()


def _cached_job_representation(source: dict, rows: list[dict], sections: list[dict], template_version: str,
                               tokenizer):
    key = (id(tokenizer), digest({"template": template_version, "job": source, "rows": rows,
                                  "sections": sections}))
    with _representation_lock:
        hit = _representation_cache.get(key)
        if hit is not None:
            _representation_cache.move_to_end(key)
            return hit[1]
    value = build_job_representation(source, rows, sections, template_version, tokenizer)
    with _representation_lock:
        # The tokenizer is kept with the entry so its id cannot be reused while cached.
        _representation_cache[key] = (tokenizer, value)
        if len(_representation_cache) > _REPRESENTATION_CACHE_SIZE:
            _representation_cache.popitem(last=False)
    return value


def clear_job_representation_cache() -> None:
    with _representation_lock:
        _representation_cache.clear()


class RetrievalRepository:
    def __init__(self, db: Session, template_version: str | None = None, tokenizer=None) -> None:
        self.db = db
        self.template_version = resolve_template(template_version)
        self.tokenizer = tokenizer

    def _canonicals(self, term_source: str, term_ids: list[UUID]) -> dict[UUID, tuple[str, str]]:
        if not term_ids:
            return {}
        result = {}
        for link in self.db.scalars(select(ApprovedTaxonomyLink).where(
            ApprovedTaxonomyLink.term_source == term_source,
            ApprovedTaxonomyLink.extracted_term_id.in_(term_ids),
        )):
            concept = link.concept
            release = concept.taxonomy_version
            if release.status == "active":
                result[link.extracted_term_id] = (concept.preferred_label, str(release.id))
        return result

    def profile_input(self, profile_id: UUID):
        from app.repositories.document_repository import DocumentRepository
        # All review statuses, so the source hash changes with any row.
        skills = DocumentRepository(self.db).list_profile_skills(profile_id)
        # Profile languages never enter the embedding.
        from app.services.language_service import profile_language_ids
        languages = profile_language_ids(self.db, skills)
        skills = [skill for skill in skills if skill.id not in languages]
        term_ids = [item.extracted_term_id for item in skills if item.extracted_term_id]
        canonicals = self._canonicals("candidate", term_ids)
        rows = []
        for skill in skills:
            canonical, release = canonicals.get(skill.extracted_term_id, ("", ""))
            if skill.extracted_term_id and canonical:
                term = self.db.get(ExtractedCandidateTerm, skill.extracted_term_id)
                if not term or (skill.raw_text, skill.normalized_text, skill.skill_type) != (
                        term.raw_text, term.normalized_text, term.term_type):
                    canonical, release = "", ""
            rows.append({"id": str(skill.id), "text": skill.raw_text, "normalized": skill.normalized_text,
                         "type": skill.skill_type, "status": skill.review_status,
                         "evidence": skill.evidence_sentence, "canonical": canonical,
                         "release": release, "term_id": str(skill.extracted_term_id or "")})
        return build_candidate_representation(rows, self.template_version)

    def job_input(self, job: Job):
        skills = list(self.db.scalars(select(JobSkill).where(JobSkill.job_id == job.id)))
        canonicals = self._canonicals("job", [item.extracted_term_id for item in skills if item.extracted_term_id])
        rows = []
        for skill in skills:
            canonical, release = canonicals.get(skill.extracted_term_id, ("", ""))
            if skill.extracted_term_id and canonical:
                term = self.db.get(ExtractedJobTerm, skill.extracted_term_id)
                if not term or (skill.raw_text, skill.normalized_text, skill.skill_type) != (
                        term.raw_text, term.normalized_text, term.term_type):
                    canonical, release = "", ""
            rows.append({"id": str(skill.id), "text": skill.raw_text, "normalized": skill.normalized_text,
                         "type": skill.skill_type, "requirement": skill.requirement_type,
                         "status": skill.review_status, "canonical": canonical,
                         "release": release, "term_id": str(skill.extracted_term_id or "")})
        source = {"title": job.title, "employment_type": job.employment_type,
                  "location": job.location, "company": job.company,
                  "description": job.cleaned_description,
                  "status": job.status}
        if self.template_version == TEMPLATE_V1:
            return build_job_representation(source, rows, [], self.template_version)
        sections = [{"id": str(s.id), "section_type": s.section_type, "heading": s.heading,
                     "content": s.content, "start_char": s.start_char, "end_char": s.end_char,
                     "confidence_score": s.confidence_score, "extraction_method": s.extraction_method}
                    for s in job.sections]
        if self.tokenizer is None:
            self.tokenizer = load_local_tokenizer()
        return _cached_job_representation(source, rows, sections, self.template_version, self.tokenizer)

    def invalidate_profile(self, profile_id: UUID) -> None:
        self.db.execute(update(CandidateProfileEmbedding).where(
            CandidateProfileEmbedding.candidate_profile_id == profile_id,
        ).values(status="stale"))
        auto_reindex.record(self.db, "profile", profile_id)

    def invalidate_job(self, job_id: UUID) -> None:
        self.db.execute(update(JobEmbedding).where(JobEmbedding.job_id == job_id).values(status="stale"))
        auto_reindex.record(self.db, "job", job_id)

    def invalidate_term(self, term_source: str, term_id: UUID) -> None:
        if term_source == "candidate":
            profile_id = self.db.scalar(select(CandidateSkill.candidate_profile_id).where(
                CandidateSkill.extracted_term_id == term_id).limit(1))
            if profile_id:
                self.invalidate_profile(profile_id)
        elif term_source == "job":
            job_id = self.db.scalar(select(ExtractedJobTerm.job_id).where(ExtractedJobTerm.id == term_id))
            if job_id:
                self.invalidate_job(job_id)

    def invalidate_all(self) -> None:
        self.db.execute(update(CandidateProfileEmbedding).values(status="stale"))
        self.db.execute(update(JobEmbedding).values(status="stale"))

    def mark_failed(self, owner_id: UUID, owner_kind: str) -> None:
        cls = CandidateProfileEmbedding if owner_kind == "profile" else JobEmbedding
        key = "candidate_profile_id" if owner_kind == "profile" else "job_id"
        self.db.execute(update(cls).where(getattr(cls, key) == owner_id,
            cls.model_id == MODEL_ID, cls.model_revision == MODEL_REVISION,
            cls.template_version == self.template_version, cls.status == "stale").values(status="failed"))

    def upsert(self, owner_id: UUID, owner_kind: str, value, embedding: list[float]) -> None:
        cls = CandidateProfileEmbedding if owner_kind == "profile" else JobEmbedding
        key = "candidate_profile_id" if owner_kind == "profile" else "job_id"
        row = self.db.scalar(select(cls).where(getattr(cls, key) == owner_id,
                cls.model_id == MODEL_ID, cls.model_revision == MODEL_REVISION,
                cls.template_version == self.template_version).with_for_update())
        if row is None:
            row = cls(**{key: owner_id}, model_id=MODEL_ID, model_revision=MODEL_REVISION,
                      template_version=self.template_version)
            self.db.add(row)
        row.embedding = embedding
        row.source_hash = value.source_hash
        row.taxonomy_fingerprint = value.taxonomy_fingerprint
        row.status = "ready"
        row.indexed_at = datetime.now(timezone.utc)
        self.db.flush()

    def profile_embedding(self, profile_id: UUID):
        return self.db.scalar(select(CandidateProfileEmbedding).where(
            CandidateProfileEmbedding.candidate_profile_id == profile_id,
            CandidateProfileEmbedding.model_id == MODEL_ID,
            CandidateProfileEmbedding.model_revision == MODEL_REVISION,
            CandidateProfileEmbedding.template_version == self.template_version))

    def exact_jobs(self, query, limit: int, offset: int = 0, sources=None, exclude_sources=None):
        """Exact cosine search over ready job vectors, optionally limited by source."""
        if (query.template_version, query.model_id, query.model_revision) != (
                self.template_version, MODEL_ID, MODEL_REVISION):
            raise ValueError("Query embedding model/template does not match retrieval configuration")
        distance = JobEmbedding.embedding.cosine_distance(query.embedding)
        return self.db.execute(select(JobEmbedding, Job, distance.label("distance"))
            .join(Job, Job.id == JobEmbedding.job_id)
            .where(JobEmbedding.status == "ready", JobEmbedding.model_id == MODEL_ID,
                   JobEmbedding.model_revision == MODEL_REVISION,
                   JobEmbedding.template_version == self.template_version,
                   Job.status == "processed",
                   *([Job.source.in_(sorted(sources))] if sources is not None else []),
                   *([Job.source.not_in(sorted(exclude_sources))] if exclude_sources else []))
            .order_by(distance, Job.id).offset(offset).limit(limit)).all()
