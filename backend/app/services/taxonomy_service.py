from pathlib import Path
from hashlib import sha256
import csv
from time import perf_counter
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.db.models import TaxonomyConcept, User
from app.repositories.taxonomy_repository import TaxonomyRepository
from app.schemas.taxonomy import (
    ReviewBandRate,
    ReviewSourceCount,
    TaxonomyReviewSummary,
    TaxonomyReviewEventRead,
    TaxonomyReviewGroup,
    TaxonomyReviewPage,
    TaxonomySelectionRead,
    OnetDataRecordRead,
    TaxonomyRelationshipRead,
    EscoOnetMappingRead,
    OccupationRead,
    TaxonomyConceptRead,
    TaxonomyImportResult,
    TaxonomyLinkCandidateRead,
    TaxonomyLinkRunResult,
    TaxonomyVersionRead,
)
from app.taxonomy.importer import TaxonomyFileParser, normalized_alternatives
from app.taxonomy.linker import TaxonomyLinker
from app.taxonomy.normalization import normalize_taxonomy_text
from app.taxonomy.packages import LIMITS, OfficialPackageParser


SOURCE_DETAILS = {
    "ESCO": (
        "European Skills, Competences, Qualifications and Occupations",
        "https://esco.ec.europa.eu/",
        "European multilingual classification of skills and occupations.",
    ),
    "ONET": (
        "O*NET",
        "https://www.onetcenter.org/",
        "United States occupational information database.",
    ),
}


def _acronym_safe(term) -> bool:
    from app.nlp.job_rules_v4 import is_short_acronym

    method = term.extraction_method or ""
    # Curated dictionary terms (SQL, AWS) have fixed labels and keep the normal linking.
    curated = method.startswith(("dictionary@", "spacy_phrase_matcher@"))
    return "@v4" in method and not curated and is_short_acronym(term.raw_text)


FROZEN_DETAIL = "Frozen for evaluation: suggestions on evaluation jobs and evaluation profiles are read-only."


class TaxonomyService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.repository = TaxonomyRepository(db)
        self.parser = TaxonomyFileParser()
        self.linker = TaxonomyLinker()

    def import_release(
        self, source_code: str, version: str, release_date: str, filename: str,
        content: bytes, is_sample: bool = False,
    ) -> TaxonomyImportResult:
        """Import a release in one transaction, rolled back on any failure."""
        try:
            return self._import_release(source_code, version, release_date, filename, content, is_sample)
        except Exception:
            self.db.rollback()
            raise

    def _import_release(
        self,
        source_code: str,
        version: str,
        release_date: str,
        filename: str,
        content: bytes,
        is_sample: bool = False,
    ) -> TaxonomyImportResult:
        source_code = source_code.upper()
        if source_code not in SOURCE_DETAILS:
            raise HTTPException(status_code=400, detail="Supported taxonomy sources are ESCO and ONET.")
        if not version.strip():
            raise HTTPException(status_code=400, detail="A taxonomy version is required.")
        started = perf_counter()
        package = None
        try:
            if len(content) > LIMITS.upload:
                raise ValueError("Taxonomy upload exceeds byte limit.")
            if Path(filename).suffix.lower() == ".zip":
                package = OfficialPackageParser().parse(content, source_code, version.strip())
                parsed = package.taxonomy
            else:
                parsed = self.parser.parse(filename, content, source_code)
        except (UnicodeDecodeError, ValueError, csv.Error) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not parsed.concepts and not parsed.occupations:
            raise HTTPException(status_code=400, detail="The import file contains no usable concepts or occupations.")

        name, homepage, description = SOURCE_DETAILS[source_code]
        self.repository.lock_source(source_code)
        source = self.repository.get_or_create_source(source_code, name, homepage, description)
        taxonomy_version = self.repository.replace_version(
            source=source,
            version=version.strip(),
            release_date=release_date.strip(),
            import_filename=filename,
            checksum=self.parser.checksum(content),
            is_sample=is_sample,
        )
        if package is not None:
            self.repository.persist_package(taxonomy_version, package)
            package.report["duration_seconds"] = round(perf_counter() - started, 3)
            taxonomy_version.import_report = dict(package.report)
            from app.repositories.retrieval_repository import RetrievalRepository
            RetrievalRepository(self.db).invalidate_all()
            self.db.commit()
            return TaxonomyImportResult(
                source_code=source_code, version=version.strip(),
                concepts_imported=len(parsed.concepts) + len(parsed.occupations),
                occupations_imported=len(parsed.occupations), is_sample=is_sample,
                relationships_imported=len(package.relationships),
                structured_records_imported=len(package.records), import_report=package.report,
            )
        concepts_by_external_id: dict[str, TaxonomyConcept] = {}
        for record in parsed.concepts:
            concept = self.repository.add_concept(
                taxonomy_version_id=taxonomy_version.id,
                external_id=record.external_id,
                preferred_label=record.preferred_label,
                normalized_label=normalize_taxonomy_text(record.preferred_label),
                description=record.description,
                concept_type=record.concept_type,
                language=record.language,
                alternative_labels=normalized_alternatives(record.alternative_labels),
                metadata_json=record.metadata,
            )
            concepts_by_external_id[record.external_id] = concept

        for record in parsed.occupations:
            concept = self.repository.add_concept(
                taxonomy_version_id=taxonomy_version.id,
                external_id=record.external_id,
                preferred_label=record.title,
                normalized_label=normalize_taxonomy_text(record.title),
                description=record.description,
                concept_type="occupation",
                language="en",
                alternative_labels=normalized_alternatives(record.alternative_labels),
                metadata_json=record.metadata,
            )
            concepts_by_external_id[record.external_id] = concept
            self.repository.add_occupation(
                taxonomy_version_id=taxonomy_version.id,
                concept_id=concept.id,
                code=record.code,
                title=record.title,
                description=record.description,
                job_zone=record.job_zone,
                metadata_json=record.metadata,
            )
        from app.repositories.retrieval_repository import RetrievalRepository
        RetrievalRepository(self.db).invalidate_all()
        self.db.commit()
        return TaxonomyImportResult(
            source_code=source_code,
            version=taxonomy_version.version,
            concepts_imported=len(parsed.concepts) + len(parsed.occupations),
            occupations_imported=len(parsed.occupations),
            is_sample=is_sample,
        )

    def import_mappings(self, version: str, filename: str, content: bytes) -> TaxonomyImportResult:
        try:
            parsed = self.parser.parse(filename, content, "ESCO")
        except (UnicodeDecodeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        imported = 0
        for record in parsed.mappings:
            concept = self.repository.find_concept_by_external_id(record.esco_external_id)
            occupation = self.repository.find_occupation_by_code(record.onet_code)
            if concept and occupation:
                self.repository.add_mapping(
                    concept.id,
                    occupation.id,
                    record.mapping_type,
                    record.confidence_score,
                    record.source,
                    version,
                )
                imported += 1
        self.db.commit()
        return TaxonomyImportResult(
            source_code="ESCO-ONET",
            version=version,
            concepts_imported=0,
            occupations_imported=0,
            mappings_imported=imported,
            is_sample=False,
        )

    def import_bundled_sample(self) -> list[TaxonomyImportResult]:
        data_path = Path(__file__).resolve().parents[3] / "data" / "sample"
        results = []
        for source_code, filename in (("ESCO", "esco_sample.json"), ("ONET", "onet_sample.json")):
            path = data_path / filename
            results.append(
                self.import_release(
                    source_code,
                    "sample-1.0",
                    "2026-09-22",
                    filename,
                    path.read_bytes(),
                    is_sample=True,
                )
            )
        mapping_path = data_path / "esco_onet_mappings_sample.json"
        mapping_result = self.import_mappings("sample-1.0", mapping_path.name, mapping_path.read_bytes())
        mapping_result.is_sample = True
        results.append(mapping_result)
        return results

    def search(self, query: str, source: str | None, concept_type: str | None, limit: int) -> list[TaxonomyConceptRead]:
        normalized = normalize_taxonomy_text(query)
        if len(normalized) < 2:
            return []
        return [self._concept_read(item) for item in self.repository.search_concepts(normalized, source, concept_type, min(limit, 100))]

    def get_concept(self, concept_id: UUID) -> TaxonomyConceptRead:
        concept = self.repository.get_concept(concept_id)
        if not concept:
            raise HTTPException(status_code=404, detail="Taxonomy concept not found.")
        return self._concept_read(concept)

    def relationships(self, concept_id: UUID, limit: int, offset: int) -> list[TaxonomyRelationshipRead]:
        self.get_concept(concept_id)
        return [TaxonomyRelationshipRead.model_validate(item)
                for item in self.repository.concept_relationships(concept_id, limit, offset)]

    def occupation_data(self, occupation_id: UUID, limit: int, offset: int) -> list[OnetDataRecordRead]:
        occupation = self.repository.get_occupation(occupation_id)
        if not occupation:
            raise HTTPException(status_code=404, detail="Occupation not found.")
        return [OnetDataRecordRead.model_validate(item)
                for item in self.repository.occupation_records(occupation, limit, offset)]

    def get_occupation(self, occupation_id: UUID) -> OccupationRead:
        occupation = self.repository.get_occupation(occupation_id)
        if not occupation:
            raise HTTPException(status_code=404, detail="Occupation not found.")
        return OccupationRead(
            id=occupation.id,
            code=occupation.code,
            title=occupation.title,
            description=occupation.description,
            job_zone=occupation.job_zone,
            source_code=occupation.taxonomy_version.source.code,
            taxonomy_version=occupation.taxonomy_version.version,
        )

    def list_versions(self) -> list[TaxonomyVersionRead]:
        return [
            TaxonomyVersionRead(
                id=item.id,
                version=item.version,
                release_date=item.release_date,
                import_filename=item.import_filename,
                status=item.status,
                is_sample=item.is_sample,
                imported_at=item.imported_at,
                source_code=item.source.code,
                source_name=item.source.name,
                checksum=item.checksum,
                import_report=item.import_report,
            )
            for item in self.repository.list_versions()
        ]

    def list_mappings(self) -> list[EscoOnetMappingRead]:
        return [
            EscoOnetMappingRead(
                id=item.id,
                esco_concept_id=item.esco_concept_id,
                esco_label=item.esco_concept.preferred_label,
                onet_occupation_id=item.onet_occupation_id,
                onet_code=item.onet_occupation.code,
                onet_title=item.onet_occupation.title,
                mapping_type=item.mapping_type,
                confidence_score=item.confidence_score,
                source=item.source,
                version=item.version,
            )
            for item in self.repository.list_mappings()
        ]

    def link_document(
        self, term_source: str, document_id: UUID, term_ids: set[UUID] | None = None
    ) -> TaxonomyLinkRunResult:
        from app.taxonomy.concept_index import active_concept_index

        index = active_concept_index(self.db)
        if not len(index):
            raise HTTPException(status_code=409, detail="Import an ESCO or O*NET taxonomy release before linking terms.")
        terms = (
            self.repository.candidate_terms_for_document(document_id)
            if term_source == "candidate"
            else self.repository.job_terms_for_document(document_id)
        )
        if term_ids is not None:
            terms = [term for term in terms if term.id in term_ids]
        candidates_created = 0
        auto_approved = 0
        rejected = self.repository.rejected_concept_ids({self.repository.pair_key(term.normalized_text) for term in terms})
        for term in terms:
            self.repository.replace_link_candidates(term_source, term.id)
            if term_source == "job" and _acronym_safe(term):
                # Short acronyms are ambiguous: exact spelling only, never approved automatically.
                ranked, unique_top = index.rank_acronym(term.raw_text), False
            else:
                ranked, unique_top = index.rank_with_top_uniqueness(term.normalized_text)
            # A rejected pair is never suggested again. When the best match was rejected, nothing is
            # approved automatically.
            excluded = rejected.get(self.repository.pair_key(term.normalized_text), set())
            if excluded:
                unique_top = unique_top and bool(ranked) and ranked[0].concept.id not in excluded
                ranked = [result for result in ranked if result.concept.id not in excluded]
            for rank, result in enumerate(ranked, start=1):
                should_auto_approve = rank == 1 and unique_top and result.confidence >= 0.95
                candidate = self.repository.add_link_candidate(
                    term_source=term_source,
                    extracted_term_id=term.id,
                    raw_text=term.raw_text,
                    normalized_text=term.normalized_text,
                    concept_id=result.concept.id,
                    match_method=result.method,
                    confidence_score=result.confidence,
                    rank=rank,
                    review_status="approved" if should_auto_approve else "pending",
                )
                candidates_created += 1
                if should_auto_approve:
                    self.repository.approve_candidate(candidate, "automatic", None)
                    auto_approved += 1
            from app.repositories.retrieval_repository import RetrievalRepository
            RetrievalRepository(self.db).invalidate_term(term_source, term.id)
        self.db.commit()
        return TaxonomyLinkRunResult(
            terms_processed=len(terms),
            candidates_created=candidates_created,
            links_auto_approved=auto_approved,
        )

    def link_document_if_taxonomy_available(
        self, term_source: str, document_id: UUID, term_ids: set[UUID] | None = None
    ) -> TaxonomyLinkRunResult | None:
        from app.taxonomy.concept_index import active_concept_index

        if not len(active_concept_index(self.db)):
            return None
        return self.link_document(term_source, document_id, term_ids=term_ids)

    def pending_links(self, scope: str = "default") -> list[TaxonomyLinkCandidateRead]:
        return [self._candidate_read(item) for item in self.repository.pending_link_candidates(scope=scope)]

    def review_link(
        self,
        candidate_id: UUID,
        review_status: str,
        concept_id: UUID | None,
        user: User,
        replace_selection: bool = False,
        expected_selection_token: str | None = None,
        approval_source: str = "human_review",
    ) -> TaxonomyLinkCandidateRead:
        try:
            candidate = self.repository.get_link_candidate(candidate_id)
            if not candidate:
                raise HTTPException(status_code=404, detail="Taxonomy link candidate not found.")
            if self.repository.is_frozen_term(candidate.term_source, candidate.extracted_term_id):
                raise HTTPException(status_code=403, detail=FROZEN_DETAIL)
            self.repository.lock_term(candidate.term_source, candidate.extracted_term_id)
            candidate = self.repository.get_link_candidate(candidate_id)
            if not candidate:
                raise HTTPException(status_code=409, detail="Suggestions changed. Refresh the review list.")
            if review_status not in {"approved", "rejected"}:
                raise HTTPException(status_code=400, detail="Invalid review status.")
            selected = self.repository.selected_link(candidate.term_source, candidate.extracted_term_id)
            token = self._selection_token(selected)
            if expected_selection_token is not None and expected_selection_token != token:
                raise HTTPException(status_code=409, detail="Selection changed. Refresh before reviewing.")
            target_concept = concept_id or candidate.concept_id
            replacing = selected and (selected.link_candidate_id != candidate.id or selected.concept_id != target_concept)
            if review_status == "approved" and replacing and (not replace_selection or expected_selection_token != token):
                raise HTTPException(status_code=409, detail="A selection already exists. Explicitly confirm its replacement.")
            before = self._review_snapshot(candidate.term_source, candidate.extracted_term_id)
            if target_concept != candidate.concept_id:
                if review_status != "approved":
                    raise HTTPException(status_code=400, detail="Concept correction requires approval.")
                concept = self.repository.get_concept(target_concept)
                if not concept:
                    raise HTTPException(status_code=404, detail="Replacement taxonomy concept not found.")
                if any(item.concept_id == target_concept for item in self.repository.term_candidates(
                        candidate.term_source, candidate.extracted_term_id)):
                    raise HTTPException(status_code=409, detail="That concept is already an alternative. Select that suggestion.")
                candidate.concept_id = concept.id
                candidate.concept = concept
                candidate.match_method = "human_correction"
                candidate.confidence_score = 1.0
            # A staff rejection applies to the term -> concept pair, and an approval withdraws it. A
            # candidate's review changes only that CV term.
            staff = approval_source != "candidate_review"
            if review_status == "approved":
                self.repository.approve_candidate(candidate, approval_source, user.id)
                if staff:
                    self.repository.remove_rejected_pair(candidate.normalized_text, candidate.concept)
            else:
                self.repository.reject_candidate(candidate, user.id)
                if staff:
                    self.repository.add_rejected_pair(candidate.normalized_text, candidate.concept, "review", user.id)
                    from app.services.link_rules import apply_pair
                    # Every other occurrence of the term outside the evaluation data.
                    apply_pair(self.db, self.repository.pair_key(candidate.normalized_text),
                               candidate.concept.external_id, candidate.concept.preferred_label, user.id)
            after = self._review_snapshot(candidate.term_source, candidate.extracted_term_id)
            if before != after:
                action = "replaced" if review_status == "approved" and replacing else review_status
                self.repository.record_review(candidate, action, user.id, before, after)
                from app.repositories.retrieval_repository import RetrievalRepository
                RetrievalRepository(self.db).invalidate_term(candidate.term_source, candidate.extracted_term_id)
            self.db.commit()
            return self._candidate_read(self.repository.get_link_candidate(candidate.id))
        except Exception:
            self.db.rollback()
            raise

    @staticmethod
    def _selection_token(selected) -> str | None:
        if not selected:
            return None
        value = f"{selected.id}:{selected.link_candidate_id}:{selected.concept_id}:{selected.approved_at.isoformat()}"
        return sha256(value.encode()).hexdigest()

    def _review_snapshot(self, term_source: str, term_id: UUID) -> dict:
        selected = self.repository.selected_link(term_source, term_id)
        return {
            "selection": None if not selected else {
                "candidate_id": str(selected.link_candidate_id) if selected.link_candidate_id else None,
                "concept_id": str(selected.concept_id), "label": selected.concept.preferred_label,
                "approved_by": str(selected.approved_by) if selected.approved_by else None,
                "approved_at": selected.approved_at.isoformat(), "source": selected.approval_source,
            },
            "candidates": [{"id": str(item.id), "concept_id": str(item.concept_id),
                "label": item.concept.preferred_label, "status": item.review_status,
                "reviewed_by": str(item.reviewed_by) if item.reviewed_by else None,
                "reviewed_at": item.reviewed_at.isoformat() if item.reviewed_at else None,
                "match_method": item.match_method, "confidence": item.confidence_score}
                for item in self.repository.term_candidates(term_source, term_id)],
        }

    def review_summary(self) -> TaxonomyReviewSummary:
        """Pending suggestions by source, match type and confidence band, with past approval rates."""
        from app.repositories.taxonomy_repository import CONFIDENCE_BANDS, REVIEW_SOURCES

        pending = self.repository.pending_summary()
        decisions = self.repository.human_decisions_by_band()
        scopes = {"live_jobs": "live", "evaluation_jobs": "evaluation", "evaluation_profiles": "evaluation"}
        by_source = [ReviewSourceCount(source=key, **pending["by_source"][key], frozen=key.startswith("evaluation"),
                                       scope=scopes.get(key, "default")) for key in REVIEW_SOURCES]
        pending_by_band: dict[str, int] = {}
        for row in pending["by_type_band"]:
            pending_by_band[row["band"]] = pending_by_band.get(row["band"], 0) + row["suggestions"]
        bands = []
        for key, _, _ in CONFIDENCE_BANDS:
            approved, rejected = decisions[key]["approved"], decisions[key]["rejected"]
            bands.append(ReviewBandRate(band=key, pending=pending_by_band.get(key, 0), approved=approved, rejected=rejected,
                                        approval_rate=round(approved / (approved + rejected), 4) if approved + rejected else None))
        return TaxonomyReviewSummary(by_source=by_source, by_type_band=pending["by_type_band"], bands=bands)

    def ensure_document_not_frozen(self, term_source: str, document_id: UUID) -> None:
        if self.repository.is_frozen_document(term_source, document_id):
            raise HTTPException(status_code=403, detail=FROZEN_DETAIL)

    def review_groups(self, state: str, query: str, limit: int, offset: int, scope: str = "default") -> TaxonomyReviewPage:
        terms = self.repository.review_terms(state, query.strip(), limit + 1, offset, scope)
        groups = [self._review_group(term_source, term_id) for term_source, term_id in terms[:limit]]
        return TaxonomyReviewPage(items=[group for group in groups if group], has_more=len(terms) > limit)

    def _review_group(self, term_source: str, term_id: UUID) -> TaxonomyReviewGroup | None:
        candidates = self.repository.term_candidates(term_source, term_id)
        if not candidates:
            return None
        selected = self.repository.selected_link(term_source, term_id)
        approved_ids = {item.id for item in candidates if item.review_status == "approved"}
        expected_ids = {selected.link_candidate_id} if selected else set()
        return TaxonomyReviewGroup(term_source=term_source, extracted_term_id=term_id,
            raw_text=candidates[0].raw_text, inconsistent=approved_ids != expected_ids,
            live_job=self.repository.is_live_job_term(term_source, term_id),
            frozen=self.repository.is_frozen_term(term_source, term_id),
            selection=TaxonomySelectionRead(candidate_id=selected.link_candidate_id,
                concept=self._concept_read(selected.concept), token=self._selection_token(selected)) if selected else None,
            candidates=[self._candidate_read(item) for item in candidates])

    def _my_cv_term_ids(self, user: User, document_id: UUID) -> list[UUID]:
        from app.db.models import CandidateProfile, CvDocument, ExtractedCandidateTerm
        from sqlalchemy import select

        profile = self.db.scalar(select(CandidateProfile).where(CandidateProfile.user_id == user.id))
        document = self.db.scalar(select(CvDocument).where(
            CvDocument.id == document_id, CvDocument.candidate_profile_id == (profile.id if profile else None)))
        if not profile or not document:
            raise HTTPException(status_code=404, detail="CV not found.")
        return list(self.db.scalars(select(ExtractedCandidateTerm.id).where(
            ExtractedCandidateTerm.cv_document_id == document.id).order_by(ExtractedCandidateTerm.start_char)))

    def my_cv_link_groups(self, user: User, document_id: UUID) -> list[TaxonomyReviewGroup]:
        """Suggestions and current selection for each extracted term of the user's own CV."""
        groups = [self._review_group("candidate", term_id) for term_id in self._my_cv_term_ids(user, document_id)]
        return [group for group in groups if group]

    def review_my_cv_link(
        self, user: User, document_id: UUID, candidate_id: UUID, review_status: str,
        replace_selection: bool = False, expected_selection_token: str | None = None,
    ) -> TaxonomyLinkCandidateRead:
        """Approve or reject a suggestion on the user's own CV term.

        Candidates choose among the suggestions only.
        """
        candidate = self.repository.get_link_candidate(candidate_id)
        if (candidate is None or candidate.term_source != "candidate"
                or candidate.extracted_term_id not in set(self._my_cv_term_ids(user, document_id))):
            raise HTTPException(status_code=404, detail="Taxonomy suggestion not found.")
        return self.review_link(candidate_id, review_status, None, user, replace_selection,
                                expected_selection_token, approval_source="candidate_review")

    def review_history(self, term_source: str, term_id: UUID, limit: int, offset: int) -> list[TaxonomyReviewEventRead]:
        return [TaxonomyReviewEventRead.model_validate(item)
                for item in self.repository.review_history(term_source, term_id, limit, offset)]

    @staticmethod
    def _concept_read(concept: TaxonomyConcept) -> TaxonomyConceptRead:
        return TaxonomyConceptRead(
            id=concept.id,
            external_id=concept.external_id,
            preferred_label=concept.preferred_label,
            description=concept.description,
            concept_type=concept.concept_type,
            language=concept.language,
            source_code=concept.taxonomy_version.source.code,
            taxonomy_version=concept.taxonomy_version.version,
            alternative_labels=[label.label for label in concept.labels],
        )

    def _candidate_read(self, candidate) -> TaxonomyLinkCandidateRead:
        return TaxonomyLinkCandidateRead(
            id=candidate.id,
            term_source=candidate.term_source,
            extracted_term_id=candidate.extracted_term_id,
            raw_text=candidate.raw_text,
            normalized_text=candidate.normalized_text,
            match_method=candidate.match_method,
            confidence_score=candidate.confidence_score,
            rank=candidate.rank,
            review_status=candidate.review_status,
            concept=self._concept_read(candidate.concept),
        )
