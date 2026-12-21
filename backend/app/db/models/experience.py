"""Candidate work entries; the employer is not stored."""
from datetime import date
from uuid import UUID, uuid4

from sqlalchemy import Boolean, CheckConstraint, Date, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin


class CandidateWorkEntry(TimestampMixin, Base):
    __tablename__ = "candidate_work_entries"
    __table_args__ = (
        CheckConstraint("end_month IS NULL OR end_month >= start_month", name="ck_work_entry_period"),
        Index("ix_candidate_work_entries_profile", "candidate_profile_id"),
        Index("ix_candidate_work_entries_source_cv", "source_cv_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    candidate_profile_id: Mapped[UUID] = mapped_column(
        ForeignKey("candidate_profiles.id", ondelete="CASCADE"), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    # First day of the month; a NULL end_month means "present".
    start_month: Mapped[date] = mapped_column(Date, nullable=False)
    end_month: Mapped[date] = mapped_column(Date, nullable=True)
    occupation_concept_id: Mapped[UUID] = mapped_column(
        ForeignKey("taxonomy_concepts.id", ondelete="SET NULL"), nullable=True)
    # "manual" or "cv_detected" (pre-filled from a CV and confirmed by the candidate).
    source: Mapped[str] = mapped_column(String(40), default="manual", nullable=False)
    # NULL for manual entries and for entries kept after their CV was deleted.
    source_cv_id: Mapped[UUID] = mapped_column(
        ForeignKey("cv_documents.id", ondelete="SET NULL"), nullable=True)

    occupation = relationship("TaxonomyConcept", lazy="joined")


class CandidatePreference(TimestampMixin, Base):
    """Per-candidate Jobs page settings."""
    __tablename__ = "candidate_preferences"

    candidate_profile_id: Mapped[UUID] = mapped_column(
        ForeignKey("candidate_profiles.id", ondelete="CASCADE"), primary_key=True)
    hide_below_experience: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
