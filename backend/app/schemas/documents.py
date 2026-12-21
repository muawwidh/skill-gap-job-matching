from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, computed_field, field_validator, model_validator


class CandidateProfileRead(BaseModel):
    id: UUID
    user_id: UUID
    headline: str
    summary: str
    consent_to_process_cv: bool
    status: str

    model_config = {"from_attributes": True}


class SkillStatusCounts(BaseModel):
    approved: int = 0
    pending: int = 0
    rejected: int = 0


class MatchingProfileCv(BaseModel):
    id: UUID
    original_filename: str
    source: str
    processed_at: datetime | None
    skills: SkillStatusCounts
    is_active: bool = False


class MatchingProfileRead(BaseModel):
    """What feeds matching: approved skills of the active CV plus manual skills.

    `unattributed_skills` are extracted skills whose source CV term no longer exists.
    """
    retrieval_status: str
    retrieval_message: str
    active_cv_id: UUID | None = None
    cvs: list[MatchingProfileCv]
    manual_skills: SkillStatusCounts
    unattributed_skills: SkillStatusCounts


class CandidateProfileUpdate(BaseModel):
    headline: str = Field(default="", max_length=255)
    summary: str = ""
    consent_to_process_cv: bool = False


class SectionRead(BaseModel):
    id: UUID
    section_type: str
    heading: str
    content: str
    start_char: int
    end_char: int
    confidence_score: float
    extraction_method: str

    model_config = {"from_attributes": True}


class CvPasteRequest(BaseModel):
    text: str = Field(min_length=1)
    original_filename: str = "pasted-cv.txt"
    consent_to_process: bool


class CvDocumentRead(BaseModel):
    id: UUID
    original_filename: str
    content_type: str
    source: str
    status: str
    raw_text: str
    cleaned_text: str
    size_bytes: int
    error_message: str
    processed_at: datetime | None
    is_active: bool = False
    sections: list[SectionRead] = []

    model_config = {"from_attributes": True}


class JobCreate(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    company: str = Field(default="", max_length=255)
    location: str = Field(default="", max_length=255)
    employment_type: str = Field(default="", max_length=80)
    description: str = Field(min_length=1)


class JobUpdate(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    company: str = Field(default="", max_length=255)
    location: str = Field(default="", max_length=255)
    employment_type: str = Field(default="", max_length=80)
    description: str = Field(min_length=1)
    status: str = "draft"


class JobRead(BaseModel):
    id: UUID
    title: str
    company: str
    location: str
    employment_type: str
    description: str
    cleaned_description: str
    status: str
    source: str
    error_message: str
    processed_at: datetime | None
    external_url: str = ""
    posted_at: datetime | None = None
    last_seen_at: datetime | None = None
    sections: list[SectionRead] = []

    model_config = {"from_attributes": True}

    @computed_field
    @property
    def attribution(self) -> dict[str, str] | None:
        """Where a live job comes from; None for manual and evaluation jobs."""
        from app.job_sources.registry import ATTRIBUTION

        if self.source not in ATTRIBUTION:
            return None
        name, url = ATTRIBUTION[self.source]
        return {"name": name, "url": url}


class ProcessingLogRead(BaseModel):
    id: UUID
    entity_type: str
    entity_id: UUID
    stage: str
    status: str
    message: str
    metadata_json: dict
    created_at: datetime

    model_config = {"from_attributes": True}


class CandidateSkillRead(BaseModel):
    id: UUID
    raw_text: str
    normalized_text: str
    skill_type: str
    evidence_sentence: str
    confidence_score: float
    review_status: str
    source: str

    model_config = {"from_attributes": True}


class ManualSkillRead(CandidateSkillRead):
    """A skill added by hand, with its ESCO area when linked."""
    esco_area: "EscoAreaRead | None" = None


class CandidateSkillTaxonomy(BaseModel):
    concept_id: UUID
    release_id: UUID
    external_id: str
    preferred_label: str
    source: str
    version: str


class EscoAreaRead(BaseModel):
    """An ESCO skill group one level below the top, e.g. "06" or "S4"."""
    code: str
    label: str


class CandidateSkillGroup(BaseModel):
    key: str
    label: str
    taxonomy: CandidateSkillTaxonomy | None = None
    esco_area: EscoAreaRead | None = None
    occurrences: list[CandidateSkillRead]


class CandidateSkillUpsert(BaseModel):
    id: UUID | None = None
    raw_text: str = Field(min_length=1, max_length=255)
    normalized_text: str = Field(min_length=1, max_length=255)
    skill_type: str = Field(default="skill", max_length=80)
    evidence_sentence: str = ""
    review_status: str = Field(default="approved", max_length=50)


class ManualSkillCreate(BaseModel):
    label: str = Field(min_length=1, max_length=255)

    @field_validator("label")
    @classmethod
    def _label(cls, value: str) -> str:
        value = " ".join(value.split())
        if not value:
            raise ValueError("The skill is required.")
        return value


class LanguageCreate(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    level: Literal["A1", "A2", "B1", "B2", "C1", "C2", "native"] | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        value = " ".join(value.split())
        if not value:
            raise ValueError("The language is required.")
        return value


class LanguageRead(BaseModel):
    """A profile language; origin is added, cv or skill_editor."""
    id: UUID
    label: str
    name: str
    level: str | None = None
    status: str
    origin: str
    evidence: str = ""


class LanguageReview(BaseModel):
    decision: Literal["approved", "rejected"]


class LanguageEntryRead(BaseModel):
    label: str
    requirement: str
    reviewed: bool = True


class LanguageCoverageRead(BaseModel):
    """Job language requirements against the candidate's confirmed languages, by name only.

    `compared` is false when the candidate has no confirmed language.
    """
    compared: bool = False
    matched: list[LanguageEntryRead] = []
    missing: list[LanguageEntryRead] = []
    note: str = ""


class CandidateSkillReviewRequest(BaseModel):
    skills: list[CandidateSkillUpsert]


class JobSkillRead(BaseModel):
    id: UUID
    raw_text: str
    normalized_text: str
    skill_type: str
    requirement_type: str
    evidence_sentence: str
    confidence_score: float
    review_status: str
    source: str
    source_section: str = ""

    model_config = {"from_attributes": True}


class JobSkillUpdate(BaseModel):
    raw_text: str = Field(min_length=1, max_length=255)
    normalized_text: str = Field(min_length=1, max_length=255)
    skill_type: str = Field(default="skill", max_length=80)
    requirement_type: str = Field(default="unknown", max_length=50)
    evidence_sentence: str = ""
    review_status: str = Field(default="approved", max_length=50)


class MatchedSkillRead(BaseModel):
    label: str
    matched_via: Literal["taxonomy_concept", "skill_name"]
    # False: an automatically extracted skill nobody reviewed.
    reviewed: bool = True
    esco_area: EscoAreaRead | None = None


class ProfileSkillRead(BaseModel):
    """One of the candidate's skills, for the skill map."""
    label: str
    esco_area: EscoAreaRead | None = None


class MissingSkillRead(BaseModel):
    label: str
    # A name-only check can miss a skill that appears under other wording.
    checked_via: Literal["taxonomy_concept", "skill_name"]
    reviewed: bool = True
    esco_area: EscoAreaRead | None = None

    @model_validator(mode="before")
    @classmethod
    def _legacy_label(cls, value):
        # Older rows store a bare label; only concept-checked skills were stored that way.
        if isinstance(value, str):
            return {"label": value, "checked_via": "taxonomy_concept"}
        return value


class PartialSkillRead(BaseModel):
    """A missing job skill that shares a direct ESCO broader concept with a candidate skill."""
    label: str
    broader_concept: str
    candidate_skill: str
    reviewed: bool = True
    esco_area: EscoAreaRead | None = None


class JobCoverageRead(BaseModel):
    """Skill coverage of one job for the signed-in candidate."""
    job_id: UUID
    matched_required: list[MatchedSkillRead]
    matched_preferred: list[MatchedSkillRead]
    missing_required: list[MissingSkillRead]
    missing_preferred: list[MissingSkillRead]
    partial_required: list[PartialSkillRead] = []
    partial_preferred: list[PartialSkillRead] = []
    candidate_skill_count: int
    job_skill_count: int
    explanation: str
    # Qualification, experience, certification and similar terms.
    not_assessed_required: list[str] = []
    not_assessed_preferred: list[str] = []
    languages: LanguageCoverageRead = LanguageCoverageRead()
    # "mentioned": no skill is marked required, so all mentioned skills count.
    coverage_basis: str = "required"
    not_needed: list[ProfileSkillRead] = []
    job: JobRead


class SkillGapRead(BaseModel):
    label: str
    missing_in: int  # number of top results that miss this skill


class SkillGapsRead(BaseModel):
    """Most frequent missing required skills in the candidate's current top results."""
    status: str
    of: int  # number of top results looked at
    gaps: list[SkillGapRead]


class JobPoolRead(BaseModel):
    """Number of live jobs searched, and the last successful import."""
    live_jobs: int
    last_import_at: datetime | None


class JobOccupationRead(BaseModel):
    """The ESCO occupation of the job title; `determined` is false when none was found."""
    determined: bool
    concept_id: UUID | None = None
    label: str | None = None
    isco_code: str | None = None
    isco_unit_group: str = ""


class RelatedExperienceRead(BaseModel):
    """Related experience for one job; never part of the order."""
    relevant_months: int
    relevant_years: float
    isco_group: str
    isco_group_label: str
    min_required_years: int
    meets_requirement: bool


class RecommendationItem(BaseModel):
    """One retrieved job with its rank and skill coverage."""
    rank: int
    job_id: UUID
    matched_required: list[MatchedSkillRead]
    matched_preferred: list[MatchedSkillRead]
    missing_required: list[MissingSkillRead]
    missing_preferred: list[MissingSkillRead]
    partial_required: list[PartialSkillRead] = []
    partial_preferred: list[PartialSkillRead] = []
    candidate_skill_count: int
    job_skill_count: int
    explanation: str
    # Qualification, experience, certification and similar terms.
    not_assessed_required: list[str] = []
    not_assessed_preferred: list[str] = []
    languages: LanguageCoverageRead = LanguageCoverageRead()
    coverage_basis: str = "required"
    # The same posting in other locations, shown as one card.
    locations: list[str] = []
    duplicate_job_ids: list[UUID] = []
    job: JobRead
    job_occupation: JobOccupationRead | None = None
    related_experience: RelatedExperienceRead | None = None
    # None: no minimum stated. Shown even when experience is not assessed.
    min_required_years: int | None = None


class RecommendationList(BaseModel):
    """One page of the top-N retrieval result for the signed-in candidate.

    `results` is empty unless `status` is "ready". `total` counts all retrieved jobs;
    `unindexed_jobs` counts active jobs without a current embedding.
    """
    status: str
    message: str
    top_n: int
    total: int
    page: int
    page_size: int
    active_jobs: int
    unindexed_jobs: int
    hide_below_experience: bool = False
    hidden_by_experience: int = 0
    # Postings folded into another card.
    collapsed_duplicates: int = 0
    has_work_entries_with_occupation: bool = False
    results: list[RecommendationItem]


class MatchPreferences(BaseModel):
    hide_below_experience: bool


class TaxonomyReleaseCounts(BaseModel):
    source: str
    version: str
    status: str
    is_sample: bool
    skills: int
    occupations: int
    other: int
    by_type: dict[str, int]


class MappingReleaseCounts(BaseModel):
    esco_version: str
    onet_version: str
    rows: int


class TaxonomyOverview(BaseModel):
    releases: list[TaxonomyReleaseCounts]
    esco_onet_mappings_total: int
    esco_onet_mappings: list[MappingReleaseCounts]


class CvCounts(BaseModel):
    uploaded: int
    processed: int
    failed: int
    failed_note: str


class CandidateOverview(BaseModel):
    accounts: int
    cvs: CvCounts


class JobOverview(BaseModel):
    total: int
    active: int
    archived: int


class ReviewCounts(BaseModel):
    approved: int
    pending: int
    rejected: int
    total: int


class SkillOverview(BaseModel):
    cv_extracted: ReviewCounts
    cv_added_manually: ReviewCounts
    job_extracted: ReviewCounts
    # Keys: "manual", "evaluation", "live".
    job_by_source: dict[str, ReviewCounts] = {}


class LinkCoverage(BaseModel):
    approved_skills: int
    approved_link: int
    pending_link: int
    no_link: int


class TaxonomyLinkOverview(BaseModel):
    cv: LinkCoverage
    job: LinkCoverage


class IndexCoverage(BaseModel):
    eligible: int
    indexed: int | None


class RetrievalIndexOverview(BaseModel):
    model_id: str
    model_revision: str
    template_version: str
    profiles: IndexCoverage
    jobs: IndexCoverage
    note: str


class SystemOverviewRead(BaseModel):
    generated_at: datetime
    taxonomy: TaxonomyOverview
    candidates: CandidateOverview
    jobs: JobOverview
    skills: SkillOverview
    taxonomy_links: TaxonomyLinkOverview
    retrieval_index: RetrievalIndexOverview


ManualSkillRead.model_rebuild()
