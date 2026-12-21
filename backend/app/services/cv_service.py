from datetime import datetime, timezone
from uuid import UUID

from fastapi import HTTPException, UploadFile, status
from sqlalchemy.orm import Session

from app.db.models import CvDocument, User
from app.repositories.document_repository import DocumentRepository
from app.schemas.documents import CvPasteRequest
from app.services.document_parser_service import DocumentParserService
from app.services.section_detection_service import SectionDetectionService
from app.services.text_cleaning_service import TextCleaningService
from app.services.taxonomy_service import TaxonomyService


class CvService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.repository = DocumentRepository(db)
        self.parser = DocumentParserService()
        self.cleaner = TextCleaningService()
        self.section_detector = SectionDetectionService()
        from app.services.cv_reextraction import build_cv_extractor

        self.skill_extractor = build_cv_extractor(db)

    async def upload_cv(self, user: User, file: UploadFile, consent_to_process: bool) -> CvDocument:
        if not consent_to_process:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Explicit consent is required before processing a CV.",
            )

        content = await file.read()
        parsed = self.parser.parse_upload(
            filename=file.filename or "uploaded-cv",
            content_type=file.content_type or "",
            content=content,
        )
        return self._create_and_process_cv(
            user=user,
            original_filename=file.filename or "uploaded-cv",
            content_type=parsed.content_type,
            source="upload",
            raw_text=parsed.text,
            size_bytes=len(content),
        )

    def paste_cv(self, user: User, payload: CvPasteRequest) -> CvDocument:
        if not payload.consent_to_process:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Explicit consent is required before processing a CV.",
            )

        parsed = self.parser.parse_text(payload.text)
        return self._create_and_process_cv(
            user=user,
            original_filename=payload.original_filename,
            content_type=parsed.content_type,
            source="paste",
            raw_text=parsed.text,
            size_bytes=len(parsed.text.encode("utf-8")),
        )

    def list_my_cvs(self, user: User) -> list[CvDocument]:
        profile = self.repository.get_or_create_candidate_profile(user.id)
        self.db.commit()
        return self._mark_active(profile.id, self.repository.list_cv_documents(profile.id))

    def get_my_cv(self, user: User, document_id: UUID) -> CvDocument:
        profile = self.repository.get_or_create_candidate_profile(user.id)
        document = self.repository.get_cv_document(document_id, profile.id)
        if not document:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="CV not found.")
        return self._mark_active(profile.id, [document])[0]

    def _mark_active(self, profile_id: UUID, documents: list[CvDocument]) -> list[CvDocument]:
        # `is_active` is an API field, not a column.
        active = self.repository.active_cv_id(profile_id)
        for document in documents:
            document.is_active = document.id == active
        return documents

    def activate_my_cv(self, user: User, document_id: UUID) -> CvDocument:
        """Use this CV for matching; the profile is re-embedded after commit."""
        document = self.get_my_cv(user, document_id)
        profile = self.repository.get_or_create_candidate_profile(user.id)
        if self.repository.set_active_cv(profile, document.id):
            self.repository.add_processing_log("candidate_profile", profile.id, "active_cv", "success",
                                               "Active CV changed.", {"cv_document_id": str(document.id)})
        self.db.commit()
        return self.get_my_cv(user, document_id)

    def delete_my_cv(self, user: User, document_id: UUID, remove_work_entries: bool = False) -> None:
        """Delete one CV, and its work entries if `remove_work_entries` is set.

        Otherwise those entries are kept without the link; manual entries always stay.
        """
        from app.repositories.work_entry_repository import WorkEntryRepository

        document = self.get_my_cv(user, document_id)
        profile = self.repository.get_or_create_candidate_profile(user.id)
        if self.repository.active_cv_id(profile.id) == document.id:
            remaining = [cv_id for cv_id in self.repository.cv_ids_newest_first(profile.id) if cv_id != document.id]
            self.repository.set_active_cv(profile, remaining[0] if remaining else None)
        WorkEntryRepository(self.db).release_cv(document.candidate_profile_id, document.id, remove_work_entries)
        self.repository.delete_cv_document(document)
        self.repository.add_processing_log("cv_document", document_id, "deletion", "success", "CV deleted.")
        self.db.commit()

    def process_cv(self, user: User, document_id: UUID) -> CvDocument:
        document = self.get_my_cv(user, document_id)
        cleaned_text = self.cleaner.clean(document.raw_text)
        document.cleaned_text = cleaned_text
        self._process_existing_cv(document)
        self.db.commit()
        self.db.refresh(document)
        return self._mark_active(document.candidate_profile_id, [document])[0]

    def _create_and_process_cv(
        self,
        user: User,
        original_filename: str,
        content_type: str,
        source: str,
        raw_text: str,
        size_bytes: int,
    ) -> CvDocument:
        profile = self.repository.get_or_create_candidate_profile(user.id)
        profile.consent_to_process_cv = True
        cleaned_text = self.cleaner.clean(raw_text)
        document = self.repository.create_cv_document(
            candidate_profile_id=profile.id,
            original_filename=original_filename,
            content_type=content_type,
            source=source,
            raw_text=raw_text,
            cleaned_text=cleaned_text,
            size_bytes=size_bytes,
        )
        self.repository.set_active_cv(profile, document.id)
        self._process_existing_cv(document)
        self.db.commit()
        self.db.refresh(document)
        return self._mark_active(profile.id, [document])[0]

    def _process_existing_cv(self, document: CvDocument) -> None:
        sections = self.section_detector.detect(document.cleaned_text)
        self.repository.replace_cv_sections(document, sections)
        terms = self.skill_extractor.extract_from_sections(
            sections=sections,
            full_text=document.cleaned_text,
            document_kind="candidate",
        )
        created_term_ids = self.repository.replace_candidate_terms(document, terms)
        if created_term_ids:
            TaxonomyService(self.db).link_document_if_taxonomy_available(
                "candidate", document.id, term_ids=set(created_term_ids)
            )
        document.status = "processed"
        document.error_message = ""
        document.processed_at = datetime.now(timezone.utc)
        self.repository.add_processing_log(
            "cv_document",
            document.id,
            "document_processing",
            "success",
            f"Detected {len(sections)} CV sections and {len(terms)} extracted terms.",
            {"section_count": len(sections), "term_count": len(terms)},
        )
