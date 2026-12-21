from datetime import datetime, timezone
from hashlib import sha256
from uuid import UUID, uuid4

from sqlalchemy import and_, case, delete, func, insert, or_, select, text
from sqlalchemy.orm import Session, selectinload

from app.db.models import (
    ApprovedTaxonomyLink,
    EscoOnetMapping,
    ExtractedCandidateTerm,
    ExtractedJobTerm,
    Occupation,
    TaxonomyConcept,
    TaxonomyLabel,
    TaxonomyLinkCandidate,
    TaxonomySource,
    TaxonomyVersion,
)
from app.db.models.taxonomy import OnetDataRecord, TaxonomyRejectedPair, TaxonomyRelationship, TaxonomyReviewEvent
from app.taxonomy.normalization import normalize_taxonomy_text


EVALUATION_PROFILE_SOURCE = "evaluation"  # candidate_profiles.source
REVIEW_SOURCES = ("candidate_cvs", "manual_jobs", "live_jobs", "evaluation_jobs", "evaluation_profiles")
# (key, inclusive lower bound, exclusive upper bound)
CONFIDENCE_BANDS = (("0.95+", 0.95, 9.0), ("0.90-0.95", 0.90, 0.95), ("0.80-0.90", 0.80, 0.90),
                    ("0.70-0.80", 0.70, 0.80), ("<0.70", -9.0, 0.70))


def confidence_band(value: float) -> str:
    return next(key for key, low, high in CONFIDENCE_BANDS if low <= value < high)


def confidence_band_expression(column):
    return case(*[(and_(column >= low, column < high), key) for key, low, high in CONFIDENCE_BANDS[:-1]],
                else_=CONFIDENCE_BANDS[-1][0])


class TaxonomyRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def lock_source(self, source_code: str) -> None:
        if self.db.bind.dialect.name == "postgresql":
            self.db.execute(text("SELECT pg_advisory_xact_lock(:key)"),
                            {"key": 401 if source_code == "ESCO" else 402})

    def persist_package(self, version: TaxonomyVersion, package) -> None:
        from app.taxonomy.importer import ConceptRecord

        concepts = list(package.taxonomy.concepts)
        concepts.extend(ConceptRecord(item.external_id, item.title, item.description, "occupation",
                                      item.alternative_labels, metadata=item.metadata)
                        for item in package.taxonomy.occupations)
        ids = {item.external_id: uuid4() for item in concepts}
        if len(ids) != len(concepts):
            raise ValueError("Duplicate package concept identifiers")
        concept_rows, labels = [], []
        for item in concepts:
            normalized = normalize_taxonomy_text(item.preferred_label)
            concept_rows.append(dict(id=ids[item.external_id], taxonomy_version_id=version.id,
                external_id=item.external_id, preferred_label=item.preferred_label, normalized_label=normalized,
                description=item.description, concept_type=item.concept_type, language=item.language,
                metadata_json=item.metadata))
            seen = {normalized, ""}
            for label in item.alternative_labels:
                label_normalized = normalize_taxonomy_text(label)
                if label_normalized not in seen:
                    seen.add(label_normalized)
                    labels.append(dict(id=uuid4(), concept_id=ids[item.external_id], label=label,
                        normalized_label=label_normalized, label_type="alternative", language=item.language))
        self._insert_batches(TaxonomyConcept, concept_rows)
        self._insert_batches(TaxonomyLabel, labels)
        self._insert_batches(Occupation, [dict(id=uuid4(), taxonomy_version_id=version.id,
            concept_id=ids[item.external_id], code=item.code, title=item.title, description=item.description,
            job_zone=item.job_zone, metadata_json=item.metadata) for item in package.taxonomy.occupations])
        self._insert_batches(TaxonomyRelationship, [dict(id=uuid4(), taxonomy_version_id=version.id,
            source_concept_id=ids[item["source"]], target_concept_id=ids[item["target"]],
            relationship_type=item["relationship_type"], metadata_json=item["metadata_json"])
            for item in package.relationships])
        self._insert_batches(OnetDataRecord, [dict(id=uuid4(), taxonomy_version_id=version.id, **item)
                                              for item in package.records])
        counts = package.report["datasets"]
        if package.records:
            for item in package.records:
                counts[item["dataset"]]["inserted"] += 1
        else:
            for item in package.taxonomy.concepts:
                counts[item.metadata["dataset"]]["inserted"] += 1
            for item in package.relationships:
                counts[item["metadata_json"]["dataset"]]["inserted"] += 1
        version.import_report = package.report
        self.db.flush()

    def _insert_batches(self, model, records: list[dict]) -> None:
        for offset in range(0, len(records), 1000):
            self.db.execute(insert(model), records[offset:offset + 1000])

    def concept_relationships(self, concept_id: UUID, limit: int, offset: int):
        return list(self.db.scalars(select(TaxonomyRelationship).where(or_(
            TaxonomyRelationship.source_concept_id == concept_id,
            TaxonomyRelationship.target_concept_id == concept_id,
        )).order_by(TaxonomyRelationship.id).offset(offset).limit(limit)))

    def occupation_records(self, occupation: Occupation, limit: int, offset: int):
        return list(self.db.scalars(select(OnetDataRecord).where(
            OnetDataRecord.taxonomy_version_id == occupation.taxonomy_version_id,
            OnetDataRecord.occupation_code == occupation.code,
        ).order_by(OnetDataRecord.dataset, OnetDataRecord.record_key).offset(offset).limit(limit)))

    def get_or_create_source(
        self, code: str, name: str, homepage_url: str, description: str
    ) -> TaxonomySource:
        source = self.db.scalar(select(TaxonomySource).where(TaxonomySource.code == code))
        if source:
            return source
        source = TaxonomySource(
            code=code, name=name, homepage_url=homepage_url, description=description
        )
        self.db.add(source)
        self.db.flush()
        return source

    def replace_version(
        self,
        source: TaxonomySource,
        version: str,
        release_date: str,
        import_filename: str,
        checksum: str,
        is_sample: bool,
    ) -> TaxonomyVersion:
        existing = self.db.scalar(
            select(TaxonomyVersion).where(
                TaxonomyVersion.source_id == source.id,
                TaxonomyVersion.version == version,
            )
        )
        if existing:
            self.db.delete(existing)
            self.db.flush()
        self.db.query(TaxonomyVersion).filter(TaxonomyVersion.source_id == source.id).update(
            {TaxonomyVersion.status: "inactive"}, synchronize_session=False
        )
        taxonomy_version = TaxonomyVersion(
            source_id=source.id,
            version=version,
            release_date=release_date,
            import_filename=import_filename,
            checksum=checksum,
            status="active",
            is_sample=is_sample,
            imported_at=datetime.now(timezone.utc),
        )
        self.db.add(taxonomy_version)
        self.db.flush()
        return taxonomy_version

    def add_concept(
        self,
        taxonomy_version_id: UUID,
        external_id: str,
        preferred_label: str,
        normalized_label: str,
        description: str,
        concept_type: str,
        language: str,
        alternative_labels: list[tuple[str, str]],
        metadata_json: dict,
    ) -> TaxonomyConcept:
        concept = TaxonomyConcept(
            taxonomy_version_id=taxonomy_version_id,
            external_id=external_id,
            preferred_label=preferred_label,
            normalized_label=normalized_label,
            description=description,
            concept_type=concept_type,
            language=language,
            metadata_json=metadata_json,
        )
        self.db.add(concept)
        self.db.flush()
        for label, normalized in alternative_labels:
            if normalized and normalized != normalized_label:
                concept.labels.append(
                    TaxonomyLabel(
                        label=label,
                        normalized_label=normalized,
                        label_type="alternative",
                        language=language,
                    )
                )
        return concept

    def add_occupation(
        self,
        taxonomy_version_id: UUID,
        concept_id: UUID | None,
        code: str,
        title: str,
        description: str,
        job_zone: int | None,
        metadata_json: dict,
    ) -> Occupation:
        occupation = Occupation(
            taxonomy_version_id=taxonomy_version_id,
            concept_id=concept_id,
            code=code,
            title=title,
            description=description,
            job_zone=job_zone,
            metadata_json=metadata_json,
        )
        self.db.add(occupation)
        self.db.flush()
        return occupation

    def active_concepts(self) -> list[TaxonomyConcept]:
        return list(
            self.db.scalars(
                select(TaxonomyConcept)
                .join(TaxonomyVersion)
                .options(
                    selectinload(TaxonomyConcept.labels),
                    selectinload(TaxonomyConcept.taxonomy_version).selectinload(TaxonomyVersion.source),
                )
                .where(TaxonomyVersion.status == "active")
            ).unique()
        )

    def esco_vocabulary_release(self) -> TaxonomyVersion | None:
        """Most recently imported active, non-sample ESCO release."""
        return self.db.scalar(
            select(TaxonomyVersion)
            .join(TaxonomySource, TaxonomySource.id == TaxonomyVersion.source_id)
            .where(TaxonomySource.code == "ESCO", TaxonomyVersion.status == "active", TaxonomyVersion.is_sample.is_(False))
            .order_by(TaxonomyVersion.imported_at.desc())
            .limit(1)
        )

    def onet_tool_release(self) -> TaxonomyVersion | None:
        """Most recently imported active, non-sample O*NET release."""
        return self.db.scalar(
            select(TaxonomyVersion)
            .join(TaxonomySource, TaxonomySource.id == TaxonomyVersion.source_id)
            .where(TaxonomySource.code == "ONET", TaxonomyVersion.status == "active", TaxonomyVersion.is_sample.is_(False))
            .order_by(TaxonomyVersion.imported_at.desc())
            .limit(1)
        )

    def onet_tool_names(self, version_id: UUID) -> list[str]:
        """Distinct O*NET tool names; the file and column differ between release formats."""
        from app.db.models.taxonomy import OnetDataRecord

        names = set()
        for dataset, key in (("software_skills.csv", "Workplace Example"), ("Technology Skills.txt", "Example")):
            names.update(value for value in self.db.scalars(
                select(OnetDataRecord.source_data[key].as_string()).where(
                    OnetDataRecord.taxonomy_version_id == version_id, OnetDataRecord.dataset == dataset).distinct())
                if value)
        return sorted(names)

    def esco_vocabulary_rows(self, version_id: UUID) -> tuple[list[tuple], list[tuple]]:
        """Skill/knowledge concepts and their non-hidden labels, as (concept ID, type, metadata)."""
        concepts = self.db.execute(
            select(TaxonomyConcept.id, TaxonomyConcept.concept_type, TaxonomyConcept.metadata_json, TaxonomyConcept.preferred_label)
            .where(TaxonomyConcept.taxonomy_version_id == version_id, TaxonomyConcept.concept_type.in_(["skill", "knowledge"]))
        ).all()
        labels = self.db.execute(
            select(TaxonomyLabel.concept_id, TaxonomyLabel.label)
            .join(TaxonomyConcept, TaxonomyConcept.id == TaxonomyLabel.concept_id)
            .where(TaxonomyConcept.taxonomy_version_id == version_id,
                   TaxonomyConcept.concept_type.in_(["skill", "knowledge"]),
                   TaxonomyLabel.label_type != "hidden")
        ).all()
        return [tuple(row) for row in concepts], [tuple(row) for row in labels]

    def search_concepts(
        self, query: str, source_code: str | None, concept_type: str | None, limit: int
    ) -> list[TaxonomyConcept]:
        pattern = f"%{query}%"
        statement = (
            select(TaxonomyConcept)
            .join(TaxonomyVersion)
            .join(TaxonomySource)
            .outerjoin(TaxonomyLabel)
            .options(
                selectinload(TaxonomyConcept.labels),
                selectinload(TaxonomyConcept.taxonomy_version).selectinload(TaxonomyVersion.source),
            )
            .where(
                TaxonomyVersion.status == "active",
                or_(
                    TaxonomyConcept.normalized_label.ilike(pattern),
                    TaxonomyConcept.preferred_label.ilike(pattern),
                    TaxonomyLabel.normalized_label.ilike(pattern),
                ),
            )
        )
        if source_code:
            statement = statement.where(TaxonomySource.code == source_code.upper())
        if concept_type:
            statement = statement.where(TaxonomyConcept.concept_type == concept_type)
        return list(self.db.scalars(statement.limit(limit)).unique())

    def get_concept(self, concept_id: UUID) -> TaxonomyConcept | None:
        return self.db.scalar(
            select(TaxonomyConcept)
            .options(
                selectinload(TaxonomyConcept.labels),
                selectinload(TaxonomyConcept.taxonomy_version).selectinload(TaxonomyVersion.source),
            )
            .where(TaxonomyConcept.id == concept_id)
        )

    def get_occupation(self, occupation_id: UUID) -> Occupation | None:
        return self.db.scalar(
            select(Occupation)
            .options(selectinload(Occupation.taxonomy_version).selectinload(TaxonomyVersion.source))
            .where(Occupation.id == occupation_id)
        )

    def list_versions(self) -> list[TaxonomyVersion]:
        return list(
            self.db.scalars(
                select(TaxonomyVersion)
                .options(selectinload(TaxonomyVersion.source))
                .order_by(TaxonomyVersion.imported_at.desc())
            )
        )

    def candidate_terms_for_document(self, document_id: UUID) -> list[ExtractedCandidateTerm]:
        return list(
            self.db.scalars(
                select(ExtractedCandidateTerm).where(
                    ExtractedCandidateTerm.cv_document_id == document_id,
                    ExtractedCandidateTerm.review_status != "rejected",
                )
            )
        )

    def job_terms_for_document(self, document_id: UUID) -> list[ExtractedJobTerm]:
        return list(
            self.db.scalars(
                select(ExtractedJobTerm).where(
                    ExtractedJobTerm.job_id == document_id,
                    ExtractedJobTerm.review_status != "rejected",
                )
            )
        )

    def replace_link_candidates(self, term_source: str, extracted_term_id: UUID) -> None:
        self.lock_term(term_source, extracted_term_id)
        self.db.execute(
            delete(ApprovedTaxonomyLink).where(
                ApprovedTaxonomyLink.term_source == term_source,
                ApprovedTaxonomyLink.extracted_term_id == extracted_term_id,
            )
        )
        self.db.execute(
            delete(TaxonomyLinkCandidate).where(
                TaxonomyLinkCandidate.term_source == term_source,
                TaxonomyLinkCandidate.extracted_term_id == extracted_term_id,
            )
        )
        self.db.flush()

    def add_link_candidate(
        self,
        term_source: str,
        extracted_term_id: UUID,
        raw_text: str,
        normalized_text: str,
        concept_id: UUID,
        match_method: str,
        confidence_score: float,
        rank: int,
        review_status: str,
    ) -> TaxonomyLinkCandidate:
        candidate = TaxonomyLinkCandidate(
            term_source=term_source,
            extracted_term_id=extracted_term_id,
            raw_text=raw_text,
            normalized_text=normalized_text,
            concept_id=concept_id,
            match_method=match_method,
            confidence_score=confidence_score,
            rank=rank,
            review_status=review_status,
        )
        self.db.add(candidate)
        self.db.flush()
        return candidate

    def approve_candidate(
        self,
        candidate: TaxonomyLinkCandidate,
        approval_source: str,
        approved_by: UUID | None,
    ) -> ApprovedTaxonomyLink:
        self.lock_term(candidate.term_source, candidate.extracted_term_id)
        now = datetime.now(timezone.utc)
        existing = self.selected_link(candidate.term_source, candidate.extracted_term_id)
        if existing is None:
            existing = ApprovedTaxonomyLink(
                term_source=candidate.term_source,
                extracted_term_id=candidate.extracted_term_id,
            )
            self.db.add(existing)
        if existing.link_candidate_id != candidate.id or existing.concept_id != candidate.concept_id:
            existing.concept_id = candidate.concept_id
            existing.link_candidate_id = candidate.id
            existing.match_method = candidate.match_method
            existing.confidence_score = candidate.confidence_score
            existing.approval_source = approval_source
            existing.approved_by = approved_by
            existing.approved_at = now
            candidate.review_status = "approved"
            candidate.reviewed_by = approved_by
            candidate.reviewed_at = now
        self.db.flush()
        self._align_review_statuses(candidate.term_source, candidate.extracted_term_id, existing, approved_by)
        self.db.flush()
        return existing

    def lock_term(self, term_source: str, extracted_term_id: UUID) -> None:
        if self.db.bind.dialect.name == "postgresql":
            key = int.from_bytes(sha256(f"taxonomy-review:{term_source}:{extracted_term_id}".encode()).digest()[:8],
                                 byteorder="big", signed=True)
            self.db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})

    def selected_link(self, term_source: str, extracted_term_id: UUID) -> ApprovedTaxonomyLink | None:
        return self.db.scalar(select(ApprovedTaxonomyLink).where(
            ApprovedTaxonomyLink.term_source == term_source,
            ApprovedTaxonomyLink.extracted_term_id == extracted_term_id,
        ).execution_options(populate_existing=True))

    def term_candidates(self, term_source: str, extracted_term_id: UUID) -> list[TaxonomyLinkCandidate]:
        return list(self.db.scalars(select(TaxonomyLinkCandidate).where(
            TaxonomyLinkCandidate.term_source == term_source,
            TaxonomyLinkCandidate.extracted_term_id == extracted_term_id,
        ).order_by(TaxonomyLinkCandidate.rank, TaxonomyLinkCandidate.id)))

    def _align_review_statuses(self, term_source: str, term_id: UUID,
                               selected: ApprovedTaxonomyLink | None, actor_id: UUID | None) -> None:
        for item in self.term_candidates(term_source, term_id):
            if selected and item.id == selected.link_candidate_id:
                if item.review_status != "approved":
                    item.review_status = "approved"
                    item.reviewed_by = selected.approved_by
                    item.reviewed_at = selected.approved_at
            elif item.review_status == "approved":
                item.review_status = "superseded"
                item.reviewed_by = actor_id
                item.reviewed_at = datetime.now(timezone.utc)

    def is_live_job_term(self, term_source: str, term_id: UUID) -> bool:
        from app.db.models import ExtractedJobTerm, Job
        from app.job_sources import NON_LIVE_SOURCES

        if term_source != "job":
            return False
        source = self.db.scalar(select(Job.source).join(ExtractedJobTerm, ExtractedJobTerm.job_id == Job.id)
                                .where(ExtractedJobTerm.id == term_id))
        return source is not None and source not in NON_LIVE_SOURCES

    @staticmethod
    def _term_sets():
        from app.db.models import CandidateProfile, CvDocument, Job
        from app.job_sources import EVALUATION_SOURCE, NON_LIVE_SOURCES

        candidate = TaxonomyLinkCandidate
        job_terms = lambda *where: select(ExtractedJobTerm.id).join(Job, Job.id == ExtractedJobTerm.job_id).where(*where)
        eval_profile_terms = (select(ExtractedCandidateTerm.id)
                              .join(CvDocument, CvDocument.id == ExtractedCandidateTerm.cv_document_id)
                              .join(CandidateProfile, CandidateProfile.id == CvDocument.candidate_profile_id)
                              .where(CandidateProfile.source == EVALUATION_PROFILE_SOURCE))
        is_job, is_cv = candidate.term_source == "job", candidate.term_source == "candidate"
        return {
            "evaluation_jobs": and_(is_job, candidate.extracted_term_id.in_(job_terms(Job.source == EVALUATION_SOURCE))),
            "evaluation_profiles": and_(is_cv, candidate.extracted_term_id.in_(eval_profile_terms)),
            "live_jobs": and_(is_job, candidate.extracted_term_id.in_(job_terms(Job.source.not_in(sorted(NON_LIVE_SOURCES))))),
        }

    @classmethod
    def review_scope_filter(cls, scope: str):
        """Filter for the link suggestions a staff review queue shows.

        "default" covers candidate CVs and manual jobs, "live" live jobs, "evaluation" the frozen
        evaluation jobs and profiles, "all" everything.
        """
        sets = cls._term_sets()
        frozen = or_(sets["evaluation_jobs"], sets["evaluation_profiles"])
        if scope == "live":
            return sets["live_jobs"]
        if scope == "evaluation":
            return frozen
        if scope == "default":
            return and_(~sets["live_jobs"], ~frozen)
        return None

    def is_frozen_term(self, term_source: str, term_id: UUID) -> bool:
        """True for terms of evaluation jobs and profiles, whose suggestions are read-only."""
        from app.db.models import CandidateProfile, CvDocument, Job
        from app.job_sources import EVALUATION_SOURCE

        if term_source == "job":
            return self.db.scalar(select(Job.source).join(ExtractedJobTerm, ExtractedJobTerm.job_id == Job.id)
                                  .where(ExtractedJobTerm.id == term_id)) == EVALUATION_SOURCE
        return self.db.scalar(select(CandidateProfile.source)
                              .join(CvDocument, CvDocument.candidate_profile_id == CandidateProfile.id)
                              .join(ExtractedCandidateTerm, ExtractedCandidateTerm.cv_document_id == CvDocument.id)
                              .where(ExtractedCandidateTerm.id == term_id)) == EVALUATION_PROFILE_SOURCE

    def is_frozen_document(self, term_source: str, document_id: UUID) -> bool:
        from app.db.models import CandidateProfile, CvDocument, Job
        from app.job_sources import EVALUATION_SOURCE

        if term_source == "job":
            return self.db.scalar(select(Job.source).where(Job.id == document_id)) == EVALUATION_SOURCE
        return self.db.scalar(select(CandidateProfile.source).join(
            CvDocument, CvDocument.candidate_profile_id == CandidateProfile.id).where(
            CvDocument.id == document_id)) == EVALUATION_PROFILE_SOURCE

    def _without_selection(self):
        candidate = TaxonomyLinkCandidate
        return ~select(ApprovedTaxonomyLink.id).where(
            ApprovedTaxonomyLink.term_source == candidate.term_source,
            ApprovedTaxonomyLink.extracted_term_id == candidate.extracted_term_id,
        ).exists()

    def pending_summary(self) -> dict:
        """Counts of pending suggestions per source, and per match type and confidence band."""
        candidate = TaxonomyLinkCandidate
        sets = self._term_sets()
        source = case((sets["evaluation_jobs"], "evaluation_jobs"), (sets["evaluation_profiles"], "evaluation_profiles"),
                      (sets["live_jobs"], "live_jobs"), (candidate.term_source == "job", "manual_jobs"),
                      else_="candidate_cvs")
        band = confidence_band_expression(candidate.confidence_score)
        pending = [candidate.review_status == "pending", self._without_selection()]
        by_source = {key: {"terms": 0, "suggestions": 0} for key in REVIEW_SOURCES}
        for key, terms, suggestions in self.db.execute(
                select(source, func.count(func.distinct(candidate.extracted_term_id)), func.count())
                .where(*pending).group_by(source)):
            by_source[key] = {"terms": terms, "suggestions": suggestions}
        by_type_band = [{"match_method": method, "band": band_key, "suggestions": count}
                        for method, band_key, count in self.db.execute(
                            select(candidate.match_method, band, func.count()).where(*pending)
                            .group_by(candidate.match_method, band).order_by(candidate.match_method, band))]
        return {"by_source": by_source, "by_type_band": by_type_band}

    def human_decisions_by_band(self) -> dict[str, dict[str, int]]:
        """The latest human decision per suggestion, by its confidence band before that decision.

        Corrections count as approvals.
        """
        latest: dict[UUID, TaxonomyReviewEvent] = {}
        for event in self.db.scalars(select(TaxonomyReviewEvent).where(
                TaxonomyReviewEvent.reviewer_id.is_not(None),
                TaxonomyReviewEvent.action.in_(("approved", "replaced", "rejected")))
                .order_by(TaxonomyReviewEvent.created_at, TaxonomyReviewEvent.id)):
            latest[event.candidate_id] = event
        result = {key: {"approved": 0, "rejected": 0} for key, _, _ in CONFIDENCE_BANDS}
        for event in latest.values():
            before = next((item for item in (event.before_state or {}).get("candidates", [])
                           if item.get("id") == str(event.candidate_id)), None)
            if before is None or before.get("confidence") is None:
                continue
            outcome = "rejected" if event.action == "rejected" else "approved"
            result[confidence_band(float(before["confidence"]))][outcome] += 1
        return result

    def review_terms(self, state: str, query: str, limit: int, offset: int, scope: str = "default"):
        candidate = TaxonomyLinkCandidate
        selected = select(ApprovedTaxonomyLink.id).where(
            ApprovedTaxonomyLink.term_source == candidate.term_source,
            ApprovedTaxonomyLink.extracted_term_id == candidate.extracted_term_id,
        ).exists()
        statement = select(candidate.term_source, candidate.extracted_term_id).group_by(
            candidate.term_source, candidate.extracted_term_id)
        if state == "pending":
            statement = statement.where(~selected, candidate.review_status == "pending")
        elif state == "selected":
            statement = statement.where(selected)
        term_id = None
        if query:
            try:
                term_id = UUID(query)
                statement = statement.where(candidate.extracted_term_id == term_id)
            except ValueError:
                statement = statement.where(candidate.raw_text.contains(query, autoescape=True))
        scope_filter = self.review_scope_filter(scope)
        if scope_filter is not None and term_id is None:  # a lookup by term ID finds the term in any scope
            statement = statement.where(scope_filter)
        return self.db.execute(statement.order_by(func.max(candidate.updated_at).desc(),
            candidate.term_source, candidate.extracted_term_id).offset(offset).limit(limit)).all()

    def record_review(self, candidate: TaxonomyLinkCandidate, action: str, reviewer_id: UUID,
                      before: dict, after: dict) -> None:
        self.db.add(TaxonomyReviewEvent(term_source=candidate.term_source, extracted_term_id=candidate.extracted_term_id,
            candidate_id=candidate.id, action=action, reviewer_id=reviewer_id,
            created_at=datetime.now(timezone.utc), before_state=before, after_state=after))
        self.db.flush()

    def review_history(self, term_source: str, term_id: UUID, limit: int, offset: int):
        return list(self.db.scalars(select(TaxonomyReviewEvent).where(
            TaxonomyReviewEvent.term_source == term_source,
            TaxonomyReviewEvent.extracted_term_id == term_id,
        ).order_by(TaxonomyReviewEvent.created_at.desc(), TaxonomyReviewEvent.id).offset(offset).limit(limit)))

    def get_link_candidate(self, candidate_id: UUID) -> TaxonomyLinkCandidate | None:
        return self.db.scalar(
            select(TaxonomyLinkCandidate)
            .options(
                selectinload(TaxonomyLinkCandidate.concept)
                .selectinload(TaxonomyConcept.taxonomy_version)
                .selectinload(TaxonomyVersion.source),
                selectinload(TaxonomyLinkCandidate.concept).selectinload(TaxonomyConcept.labels),
            )
            .where(TaxonomyLinkCandidate.id == candidate_id)
            .execution_options(populate_existing=True)
        )

    def pending_link_candidates(self, limit: int = 200, scope: str = "default") -> list[TaxonomyLinkCandidate]:
        scope_filter = self.review_scope_filter(scope)
        return list(
            self.db.scalars(
                select(TaxonomyLinkCandidate)
                .options(
                    selectinload(TaxonomyLinkCandidate.concept)
                    .selectinload(TaxonomyConcept.taxonomy_version)
                    .selectinload(TaxonomyVersion.source),
                    selectinload(TaxonomyLinkCandidate.concept).selectinload(TaxonomyConcept.labels),
                )
                .where(TaxonomyLinkCandidate.review_status == "pending")
                .where(*([scope_filter] if scope_filter is not None else []))
                .where(~select(ApprovedTaxonomyLink.id).where(and_(
                    ApprovedTaxonomyLink.term_source == TaxonomyLinkCandidate.term_source,
                    ApprovedTaxonomyLink.extracted_term_id == TaxonomyLinkCandidate.extracted_term_id,
                )).exists())
                .order_by(
                    TaxonomyLinkCandidate.confidence_score.desc(),
                    TaxonomyLinkCandidate.created_at.desc(),
                )
                .limit(limit)
            ).unique()
        )

    def reject_candidate(self, candidate: TaxonomyLinkCandidate, reviewed_by: UUID) -> None:
        self.lock_term(candidate.term_source, candidate.extracted_term_id)
        selected = self.selected_link(candidate.term_source, candidate.extracted_term_id)
        if selected and (selected.link_candidate_id == candidate.id or (
                selected.link_candidate_id is None and selected.concept_id == candidate.concept_id)):
            self.db.delete(selected)
            selected = None
        if candidate.review_status != "rejected":
            candidate.review_status = "rejected"
            candidate.reviewed_by = reviewed_by
            candidate.reviewed_at = datetime.now(timezone.utc)
        self._align_review_statuses(candidate.term_source, candidate.extracted_term_id, selected, reviewed_by)
        self.db.flush()

    @staticmethod
    def pair_key(text: str) -> str:
        """Normalized term text, the term side of a rejected pair."""
        return normalize_taxonomy_text(text or "")

    def rejected_concepts(self, keys: set[str]) -> dict[str, set[str]]:
        """Rejected external concept IDs per normalized term text."""
        result: dict[str, set[str]] = {}
        if not keys:
            return result
        for key, external_id in self.db.execute(select(
                TaxonomyRejectedPair.normalized_text, TaxonomyRejectedPair.concept_external_id)
                .where(TaxonomyRejectedPair.normalized_text.in_(sorted(keys)))):
            result.setdefault(key, set()).add(external_id)
        return result

    def rejected_concept_ids(self, keys: set[str]) -> dict[str, set[UUID]]:
        """Like `rejected_concepts`, but with database concept IDs from any stored release."""
        by_key = self.rejected_concepts(keys)
        external_ids = {value for values in by_key.values() for value in values}
        if not external_ids:
            return {}
        ids: dict[str, set[UUID]] = {}
        for concept_id, external_id in self.db.execute(select(TaxonomyConcept.id, TaxonomyConcept.external_id)
                                                       .where(TaxonomyConcept.external_id.in_(sorted(external_ids)))):
            ids.setdefault(external_id, set()).add(concept_id)
        return {key: {concept_id for value in values for concept_id in ids.get(value, set())}
                for key, values in by_key.items()}

    def add_rejected_pair(self, text: str, concept: TaxonomyConcept, origin: str,
                          created_by: UUID | None) -> TaxonomyRejectedPair | None:
        """Store the pair once; returns the new row, or None when it already existed."""
        key = self.pair_key(text)
        if not key or self.db.scalar(select(TaxonomyRejectedPair.id).where(
                TaxonomyRejectedPair.normalized_text == key,
                TaxonomyRejectedPair.concept_external_id == concept.external_id)):
            return None
        row = TaxonomyRejectedPair(normalized_text=key, concept_external_id=concept.external_id,
                                   concept_label=concept.preferred_label, origin=origin, created_by=created_by)
        self.db.add(row)
        self.db.flush()
        return row

    def remove_rejected_pair(self, text: str, concept: TaxonomyConcept) -> int:
        result = self.db.execute(delete(TaxonomyRejectedPair).where(
            TaxonomyRejectedPair.normalized_text == self.pair_key(text),
            TaxonomyRejectedPair.concept_external_id == concept.external_id))
        self.db.flush()
        return result.rowcount or 0

    def rejected_pairs(self) -> list[TaxonomyRejectedPair]:
        return list(self.db.scalars(select(TaxonomyRejectedPair).order_by(
            TaxonomyRejectedPair.normalized_text, TaxonomyRejectedPair.concept_label)))

    def find_concept_by_external_id(self, external_id: str) -> TaxonomyConcept | None:
        return self.db.scalar(
            select(TaxonomyConcept).where(TaxonomyConcept.external_id == external_id)
        )

    def find_occupation_by_code(self, code: str) -> Occupation | None:
        return self.db.scalar(select(Occupation).where(Occupation.code == code))

    def add_mapping(
        self,
        esco_concept_id: UUID,
        onet_occupation_id: UUID,
        mapping_type: str,
        confidence_score: float,
        source: str,
        version: str,
    ) -> EscoOnetMapping:
        mapping = self.db.scalar(
            select(EscoOnetMapping).where(
                EscoOnetMapping.esco_concept_id == esco_concept_id,
                EscoOnetMapping.onet_occupation_id == onet_occupation_id,
            )
        )
        if mapping is None:
            mapping = EscoOnetMapping(
                esco_concept_id=esco_concept_id,
                onet_occupation_id=onet_occupation_id,
            )
            self.db.add(mapping)
        mapping.mapping_type = mapping_type
        mapping.confidence_score = confidence_score
        mapping.source = source
        mapping.version = version
        self.db.flush()
        return mapping

    def list_mappings(self) -> list[EscoOnetMapping]:
        return list(
            self.db.scalars(
                select(EscoOnetMapping)
                .options(
                    selectinload(EscoOnetMapping.esco_concept),
                    selectinload(EscoOnetMapping.onet_occupation),
                )
                .order_by(EscoOnetMapping.created_at.desc())
            )
        )

    def overview_concept_counts(self) -> list[tuple]:
        """Concept counts per release and type."""
        return list(self.db.execute(
            select(TaxonomySource.code, TaxonomyVersion.version, TaxonomyVersion.status,
                   TaxonomyVersion.is_sample, TaxonomyConcept.concept_type, func.count(TaxonomyConcept.id))
            .join(TaxonomyVersion, TaxonomyVersion.source_id == TaxonomySource.id)
            .outerjoin(TaxonomyConcept, TaxonomyConcept.taxonomy_version_id == TaxonomyVersion.id)
            .group_by(TaxonomySource.code, TaxonomyVersion.version, TaxonomyVersion.status,
                      TaxonomyVersion.is_sample, TaxonomyConcept.concept_type)
            .order_by(TaxonomySource.code, TaxonomyVersion.version, TaxonomyConcept.concept_type)
        ).all())

    def overview_mapping_counts(self) -> list[tuple]:
        """Counts of ESCO-O*NET mapping rows per release pair."""
        esco_version = TaxonomyVersion.__table__.alias("esco_version")
        onet_version = TaxonomyVersion.__table__.alias("onet_version")
        return list(self.db.execute(
            select(esco_version.c.version, onet_version.c.version, func.count(EscoOnetMapping.id))
            .join(TaxonomyConcept, TaxonomyConcept.id == EscoOnetMapping.esco_concept_id)
            .join(esco_version, esco_version.c.id == TaxonomyConcept.taxonomy_version_id)
            .join(Occupation, Occupation.id == EscoOnetMapping.onet_occupation_id)
            .join(onet_version, onet_version.c.id == Occupation.taxonomy_version_id)
            .group_by(esco_version.c.version, onet_version.c.version)
            .order_by(esco_version.c.version, onet_version.c.version)
        ).all())
