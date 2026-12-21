"""Job recommendations: top-N retrieval, explained by skill coverage.

The retrieval order is the ranking; coverage never changes it.
"""
from dataclasses import dataclass, field
from fractions import Fraction
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.db.models import Job, User
from app.repositories.document_repository import DocumentRepository

# Other term types, such as qualification or certification, are listed as not assessed.
SKILL_LIKE_TYPES = frozenset({"skill", "tool", "domain_knowledge", "language"})
# Proficiency levels cannot be checked from a skill list.
JOB_ASSESSED_TYPES = SKILL_LIKE_TYPES - {"language"}
MATCHED_VIA_CONCEPT = "taxonomy_concept"
MATCHED_VIA_NAME = "skill_name"
CHECKED_VIA_CONCEPT = "taxonomy_concept"
CHECKED_VIA_NAME = "skill_name"
# Job concept -> {direct ESCO broader concept: label}.
BroaderMap = dict[UUID, dict[UUID, str]]
PAGE_SIZES = (10, 25, 50)
DEFAULT_PAGE_SIZE = 10


@dataclass(frozen=True)
class SkillItem:
    name: str
    skill_type: str
    concept_id: UUID | None = None
    concept_label: str | None = None
    requirement: str = ""
    # False for a pending skill on a live job.
    reviewed: bool = True


@dataclass
class CoverageResult:
    matched_required: list[dict] = field(default_factory=list)
    matched_preferred: list[dict] = field(default_factory=list)
    missing_required: list[dict] = field(default_factory=list)
    missing_preferred: list[dict] = field(default_factory=list)
    partial_required: list[dict] = field(default_factory=list)
    partial_preferred: list[dict] = field(default_factory=list)
    not_assessed_required: list[str] = field(default_factory=list)
    not_assessed_preferred: list[str] = field(default_factory=list)
    candidate_skill_count: int = 0

    @property
    def required_total(self) -> int:
        return len(self.matched_required) + len(self.partial_required) + len(self.missing_required)

    @property
    def preferred_total(self) -> int:
        return len(self.matched_preferred) + len(self.partial_preferred) + len(self.missing_preferred)


@dataclass
class _JobGroup:
    label: str
    concept_id: UUID | None
    names: set[str]
    required: bool
    reviewed: bool = False


def _sorted_labels(values) -> list[str]:
    return sorted(set(values), key=lambda value: (value.casefold(), value))


def _job_groups(job_items: list[SkillItem]) -> list[_JobGroup]:
    # An unlinked occurrence joins the concept group with the same name. `unknown` counts as
    # preferred; required wins when a skill is listed both ways.
    by_concept: dict[UUID, _JobGroup] = {}
    for item in job_items:
        if item.concept_id is None:
            continue
        group = by_concept.setdefault(
            item.concept_id, _JobGroup(item.concept_label or item.name, item.concept_id, set(), False)
        )
        group.names.add(item.name)
        group.required |= item.requirement == "required"
        group.reviewed |= item.reviewed
    by_name: dict[str, _JobGroup] = {}
    for item in job_items:
        if item.concept_id is not None:
            continue
        group = next((g for g in by_concept.values() if item.name in g.names), None)
        if group is None:
            group = by_name.setdefault(item.name, _JobGroup(item.name, None, {item.name}, False))
        group.required |= item.requirement == "required"
        group.reviewed |= item.reviewed
    return [*by_concept.values(), *by_name.values()]


def compute_coverage(candidate_items: list[SkillItem], job_items: list[SkillItem],
                     broader: BroaderMap | None = None) -> CoverageResult:
    """Compare approved candidate and job skills by concept when both are linked, else by name.

    With `broader`, a missing skill is related when it shares a direct ESCO broader concept with
    a candidate skill. A skill missing by name only may still be in the CV under other wording.
    """
    candidate = [item for item in candidate_items if item.skill_type in SKILL_LIKE_TYPES]
    candidate_concepts = {item.concept_id for item in candidate if item.concept_id is not None}
    unlinked_candidate_names = {item.name for item in candidate if item.concept_id is None}
    all_candidate_names = {item.name for item in candidate}
    # Broader concept ID -> (broader label, candidate skill label).
    candidate_broader: dict[UUID, tuple[str, str]] = {}
    for item in sorted((i for i in candidate if i.concept_id is not None),
                       key=lambda i: ((i.concept_label or i.name).casefold(), str(i.concept_id))):
        for parent_id, parent_label in (broader or {}).get(item.concept_id, {}).items():
            candidate_broader.setdefault(parent_id, (parent_label, item.concept_label or item.name))

    result = CoverageResult(candidate_skill_count=len(candidate))
    for group in _job_groups([item for item in job_items if item.skill_type in JOB_ASSESSED_TYPES]):
        if group.concept_id is not None:
            checked_via = CHECKED_VIA_CONCEPT
            if group.concept_id in candidate_concepts:
                via = MATCHED_VIA_CONCEPT
            elif group.names & unlinked_candidate_names:
                via = MATCHED_VIA_NAME
            else:
                via = None
        else:
            checked_via = CHECKED_VIA_NAME
            via = MATCHED_VIA_NAME if group.names & all_candidate_names else None
        shared = sorted(
            (candidate_broader[parent_id] for parent_id in (broader or {}).get(group.concept_id, {})
             if parent_id in candidate_broader),
            key=lambda pair: (pair[0].casefold(), pair[1].casefold()),
        ) if via is None and group.concept_id is not None else []
        # One approved occurrence makes the whole group reviewed.
        flag = {} if group.reviewed else {"reviewed": False}
        if via is not None:
            target = result.matched_required if group.required else result.matched_preferred
            target.append({"label": group.label, "matched_via": via, **flag})
        elif shared:
            target = result.partial_required if group.required else result.partial_preferred
            target.append({"label": group.label, "broader_concept": shared[0][0], "candidate_skill": shared[0][1],
                           **flag})
        else:
            target = result.missing_required if group.required else result.missing_preferred
            target.append({"label": group.label, "checked_via": checked_via, **flag})

    def by_label(entry: dict) -> tuple[str, str]:
        return entry["label"].casefold(), entry["label"]

    for entries in (result.matched_required, result.matched_preferred,
                    result.partial_required, result.partial_preferred,
                    result.missing_required, result.missing_preferred):
        entries.sort(key=by_label)
    other = [item for item in job_items if item.skill_type not in JOB_ASSESSED_TYPES]
    result.not_assessed_required = _sorted_labels(i.name for i in other if i.requirement == "required")
    result.not_assessed_preferred = _sorted_labels(
        i.name for i in other if i.requirement != "required" and i.name not in result.not_assessed_required
    )
    return result


def _coverage_line(kind: str, matched: list[dict], missing: list[dict], partial: list[dict] = ()) -> str:
    total = len(matched) + len(partial) + len(missing)
    if total == 0:
        return f"This job lists no comparable {kind} skills."
    line = f"{kind.capitalize()} skills: {len(matched)} of {total} matched"
    if matched:
        line += " (" + ", ".join(entry["label"] for entry in matched) + ")"
    if partial:
        line += "; related skill in your profile: " + ", ".join(entry["label"] for entry in partial)
    if missing:
        line += "; missing: " + ", ".join(entry["label"] for entry in missing)
    return line + "."


def build_explanation(result: CoverageResult) -> str:
    """Describe coverage using only the structured result lists."""
    lines = [
        _coverage_line("required", result.matched_required, result.missing_required, result.partial_required),
        _coverage_line("preferred", result.matched_preferred, result.missing_preferred, result.partial_preferred),
    ]
    for entry in result.partial_required + result.partial_preferred:
        lines.append(f"{entry['label']}: not in your CV, but related: you have {entry['candidate_skill']} "
                     f"(same ESCO area: {entry['broader_concept']}).")
    unreviewed = [entry["label"] for entry in (result.matched_required + result.matched_preferred
                                               + result.partial_required + result.partial_preferred
                                               + result.missing_required + result.missing_preferred)
                  if entry.get("reviewed") is False]
    if unreviewed:
        lines.append("Automatically extracted, not reviewed: " + ", ".join(unreviewed) + ".")
    by_name = [entry["label"] for entry in result.missing_required + result.missing_preferred
               if entry["checked_via"] == CHECKED_VIA_NAME]
    if by_name:
        lines.append("Checked by name only (may appear in your CV under a different wording): "
                     + ", ".join(by_name) + ".")
    if result.not_assessed_required:
        lines.append("Also required — not assessed by the system: " + ", ".join(result.not_assessed_required) + ".")
    if result.not_assessed_preferred:
        lines.append("Also preferred — not assessed by the system: " + ", ".join(result.not_assessed_preferred) + ".")
    return "\n".join(lines)


LANGUAGE_TYPE = "language"
NO_LANGUAGES_NOTE = "Add your languages on My profile to compare."


def _area(areas: dict[UUID, tuple[str, str]], concept_id: UUID | None) -> dict | None:
    area = areas.get(concept_id) if concept_id is not None else None
    return {"code": area[0], "label": area[1]} if area else None


def _not_needed(candidate_items: list[SkillItem], groups: list[_JobGroup]) -> list[SkillItem]:
    job_concepts = {group.concept_id for group in groups if group.concept_id is not None}
    job_names = {name for group in groups for name in group.names}
    kept: dict[object, SkillItem] = {}
    for item in candidate_items:
        if item.skill_type not in SKILL_LIKE_TYPES or item.name in job_names:
            continue
        if item.concept_id is not None and item.concept_id in job_concepts:
            continue
        kept.setdefault(item.concept_id or item.name, item)
    return sorted(kept.values(), key=lambda item: ((item.concept_label or item.name).casefold(), item.name))


def compare_languages(candidate_languages: set[str], job_items: list[SkillItem], result: CoverageResult) -> dict:
    """Compare job languages with the candidate's confirmed languages, by name only.

    Compared languages leave the not-assessed lists of `result`; without a confirmed language
    nothing is compared.
    """
    required: dict[str, bool] = {}
    reviewed: dict[str, bool] = {}
    for item in job_items:
        if item.skill_type == LANGUAGE_TYPE:
            required[item.name] = required.get(item.name, False) or item.requirement == "required"
            reviewed[item.name] = reviewed.get(item.name, False) or item.reviewed
    if not required:
        return {"compared": False, "matched": [], "missing": [], "note": ""}
    if not candidate_languages:
        return {"compared": False, "matched": [], "missing": [], "note": NO_LANGUAGES_NOTE}
    names = set(required)
    result.not_assessed_required = [label for label in result.not_assessed_required if label not in names]
    result.not_assessed_preferred = [label for label in result.not_assessed_preferred if label not in names]
    out: dict = {"compared": True, "matched": [], "missing": [], "note": ""}
    for name in sorted(names):
        entry = {"label": name[:1].upper() + name[1:], "requirement": "required" if required[name] else "preferred",
                 "reviewed": reviewed[name]}
        out["matched" if name in candidate_languages else "missing"].append(entry)
    return out


def _language_line(languages: dict) -> str:
    if not languages["compared"]:
        return ""
    matched = [entry["label"] for entry in languages["matched"]]
    missing = [entry["label"] for entry in languages["missing"]]
    line = f"\nLanguages: {len(matched)} of {len(matched) + len(missing)} matched by name"
    if matched:
        line += " (in your profile: " + ", ".join(matched) + ")"
    if missing:
        line += "; not found in your profile: " + ", ".join(missing)
    return line + "."


SKILL_GAP_TOP = 10

PROFILE_MESSAGES = {
    "ready": "",
    "profile_not_ready": "Add a CV with consent to processing to build your matching profile.",
    "no_approved_skills": "Approve at least one skill on the CVs page. Your matching profile is built "
                          "from approved skills only.",
    "profile_not_indexed": "Your matching profile is being updated, so jobs cannot be shown yet. This "
                           "happens automatically after your skills change; if this message stays, job "
                           "search is unavailable on the server.",
    "retrieval_unavailable": "Job search is unavailable on the server right now. Please contact the "
                             "administrator.",
}


def coverage_ranking_key(match, similarity: float | None) -> tuple:
    """Sort key by skill coverage, used only for the offline comparison.

    Jobs without required skills sort last, and equal fractions favour more matched skills.
    A missing similarity sorts after a present one.
    """
    required_total = len(match.matched_required) + len(match.missing_required)
    preferred_total = len(match.matched_preferred) + len(match.missing_preferred)
    required = Fraction(len(match.matched_required), required_total) if required_total else Fraction(0)
    preferred = Fraction(len(match.matched_preferred), preferred_total) if preferred_total else Fraction(0)
    return (
        required_total == 0, -required,
        preferred_total == 0, -preferred,
        -len(match.matched_required), -len(match.matched_preferred),
        similarity is None, -(similarity or 0.0),
        str(match.job_id),
    )


class MatchingService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.repository = DocumentRepository(db)

    def refresh_my_recommendations(self, user: User, page: int = 1, page_size: int = DEFAULT_PAGE_SIZE) -> dict:
        recommendations = self.list_my_recommendations(user, page, page_size)
        self.repository.add_processing_log(
            "candidate_profile",
            self.repository.get_or_create_candidate_profile(user.id).id,
            "job_matching",
            "success",
            f"Refreshed skill coverage for {len(recommendations['results'])} retrieved jobs.",
            {"job_count": len(recommendations["results"]), "total": recommendations["total"],
             "page": recommendations["page"], "status": recommendations["status"]},
        )
        self.db.commit()
        return recommendations

    def list_my_recommendations(self, user: User, page: int = 1, page_size: int = DEFAULT_PAGE_SIZE) -> dict:
        """Top-N retrieval, with skill coverage for the jobs on one page.

        `rank` is the overall retrieval rank; a page past the end is clamped to the last page.
        """
        from app.core.config import settings
        from app.services.retrieval_service import RetrievalService

        from app.job_sources import candidate_excluded_sources

        top_n = settings.RECOMMENDATION_TOP_N
        excluded = candidate_excluded_sources()
        profile = self.repository.get_or_create_candidate_profile(user.id)
        retrieval = RetrievalService(self.db)
        active_jobs = [job for job in self.repository.list_jobs(include_archived=False) if job.source not in excluded]
        state, query = retrieval.profile_readiness(user)
        from app.repositories.work_entry_repository import WorkEntryRepository
        from app.services.experience_service import ExperienceService

        experience = ExperienceService(self.db)
        periods = experience.candidate_periods(profile.id)
        preference = WorkEntryRepository(self.db).preference(profile.id)
        hide_below = bool(preference and preference.hide_below_experience)
        hidden: list[UUID] = []

        def keep(job: Job) -> bool:
            # Jobs without an assessment are never hidden.
            assessment = experience.assess(job, experience.job_occupation(job), periods)
            if assessment is not None and not assessment["meets_requirement"]:
                hidden.append(job.id)
                return False
            return True

        rows: list[dict] = []
        if state == "ready":
            try:
                # Applied inside retrieval, before the top-N cut.
                rows = self._retrieve(retrieval, query, top_n, excluded, keep if hide_below and periods else None)
            except (RuntimeError, ValueError):
                # e.g. the tokenizer needed to check job freshness is missing
                state = "retrieval_unavailable"
        jobs = {job.id: job for job in active_jobs}
        from app.matching.duplicates import collapse_duplicates

        # Ranks follow the collapsed list.
        groups = collapse_duplicates([jobs[row["job_id"]] for row in rows if row["job_id"] in jobs])
        ranked = [group.job for group in groups]
        group_of = {group.job.id: group for group in groups}
        collapsed = sum(len(group.duplicates) for group in groups)
        last_page = max(1, -(-len(ranked) // page_size))
        page = min(max(1, page), last_page)
        start = (page - 1) * page_size
        results = []
        if ranked[start:start + page_size]:
            candidate_items = self._candidate_items(profile.id)
            languages = self._candidate_languages(profile.id)
            for offset, job in enumerate(ranked[start:start + page_size], start=1):
                occupation = experience.job_occupation(job)
                group = group_of[job.id]
                results.append({"rank": start + offset, **self._coverage(job, candidate_items, languages),
                                "locations": group.locations,
                                "duplicate_job_ids": [other.id for other in group.duplicates],
                                "job_occupation": occupation,
                                "related_experience": experience.assess(job, occupation, periods),
                                "min_required_years": experience.minimum_years(job)})
        # Before the commit, which would expire and reload every active job one by one.
        unindexed = self._unindexed_job_count(retrieval, active_jobs, excluded)
        # Only a newly created empty profile is written here.
        self.db.commit()
        return {"status": state, "message": PROFILE_MESSAGES[state], "top_n": top_n,
                "total": len(ranked), "page": page, "page_size": page_size,
                "active_jobs": len(active_jobs), "unindexed_jobs": unindexed,
                "hide_below_experience": hide_below, "hidden_by_experience": len(hidden),
                "collapsed_duplicates": collapsed,
                "has_work_entries_with_occupation": bool(periods), "results": results}

    @staticmethod
    def _retrieve(retrieval, query, top_n: int, exclude_sources=frozenset(), keep=None) -> list[dict]:
        if keep is None:
            return retrieval.retrieve(query, top_n, exclude_sources=exclude_sources)
        return retrieval.retrieve(query, top_n, exclude_sources=exclude_sources, keep=keep)

    @staticmethod
    def _unindexed_job_count(retrieval, active_jobs: list[Job], exclude_sources=frozenset()) -> int:
        # Uses the stored status: rebuilding every representation takes far too long per request.
        ready = retrieval.ready_job_ids(exclude_sources)
        return sum(1 for job in active_jobs if job.id not in ready)

    def my_skill_gaps(self, user: User, top: int = SKILL_GAP_TOP, limit: int = 5) -> dict:
        """Missing required skills that occur most often in the candidate's current top results.

        Each skill counts once per job; ties go by label. The experience filter applies.
        """
        recommendations = self.list_my_recommendations(user, 1, top)
        counts: dict[str, list] = {}
        for item in recommendations["results"]:
            for key, label in {m["label"].casefold(): m["label"] for m in item["missing_required"]}.items():
                counts.setdefault(key, [label, 0])[1] += 1
        gaps = sorted(counts.values(), key=lambda entry: (-entry[1], entry[0].casefold(), entry[0]))[:limit]
        return {"status": recommendations["status"], "of": len(recommendations["results"]),
                "gaps": [{"label": label, "missing_in": count} for label, count in gaps]}

    def job_pool(self) -> dict:
        """Number of active live jobs, and when the last import succeeded."""
        from sqlalchemy import func, select

        from app.db.models import ProcessingLog
        from app.job_sources import NON_LIVE_SOURCES, candidate_excluded_sources
        from app.services.job_import_service import IMPORT_ENTITY

        excluded = candidate_excluded_sources() | NON_LIVE_SOURCES
        live = sum(1 for job in self.repository.list_jobs(include_archived=False) if job.source not in excluded)
        last = self.db.scalar(select(func.max(ProcessingLog.created_at)).where(
            ProcessingLog.entity_type == IMPORT_ENTITY, ProcessingLog.status.in_(["success", "partial"])))
        return {"live_jobs": live, "last_import_at": last}

    def set_hide_below_experience(self, user: User, value: bool) -> dict:
        """Remember the related-experience filter switch."""
        from app.repositories.work_entry_repository import WorkEntryRepository

        profile = self.repository.get_or_create_candidate_profile(user.id)
        WorkEntryRepository(self.db).set_hide_below_experience(profile.id, value)
        self.db.commit()
        return {"hide_below_experience": value}

    def match_my_job(self, user: User, job_id: UUID) -> dict:
        """Coverage of one active job for the candidate."""
        profile = self.repository.get_or_create_candidate_profile(user.id)
        from app.job_sources import candidate_excluded_sources

        job = self.repository.get_job(job_id)
        if not job or job.status == "archived" or job.source in candidate_excluded_sources():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found.")
        coverage = self._coverage(job, self._candidate_items(profile.id), self._candidate_languages(profile.id),
                                  with_profile=True)
        self.db.commit()
        return coverage

    def _candidate_languages(self, candidate_profile_id: UUID) -> set[str]:
        return {skill.normalized_text for skill in self.repository.list_matchable_candidate_skills(candidate_profile_id)
                if skill.skill_type == LANGUAGE_TYPE}

    def _candidate_items(self, candidate_profile_id: UUID) -> list[SkillItem]:
        from app.services.language_service import profile_language_ids

        skills = self.repository.list_matchable_candidate_skills(candidate_profile_id)
        # Profile languages are compared separately, never as skills.
        languages = profile_language_ids(self.db, skills)
        skills = [skill for skill in skills if skill.id not in languages]
        concepts = self.repository.approved_skill_concepts("candidate", skills)
        return [self._item(skill, concepts.get(skill.id), "") for skill in skills]

    def _job_items(self, job_id: UUID, include_unreviewed: bool = False) -> list[SkillItem]:
        skills = self.repository.list_matchable_job_skills(job_id, include_unreviewed)
        concepts = self.repository.approved_skill_concepts("job", skills)
        return [self._item(skill, concepts.get(skill.id), skill.requirement_type) for skill in skills]

    @staticmethod
    def _item(skill, concept: tuple[UUID, str] | None, requirement: str) -> SkillItem:
        return SkillItem(
            name=skill.normalized_text,
            skill_type=skill.skill_type,
            concept_id=concept[0] if concept else None,
            concept_label=concept[1] if concept else None,
            requirement=requirement,
            reviewed=skill.review_status == "approved",
        )

    def _coverage(self, job: Job, candidate_items: list[SkillItem], candidate_languages: set[str] | None = None,
                  with_profile: bool = False) -> dict:
        from app.job_sources import NON_LIVE_SOURCES

        # Live jobs are rarely reviewed, so their pending skills count, flagged as not reviewed.
        job_items = self._job_items(job.id, include_unreviewed=job.source not in NON_LIVE_SOURCES)
        concepts = {item.concept_id for item in candidate_items + job_items if item.concept_id is not None}
        broader = self.repository.specific_esco_broader_concepts(concepts)
        result = compute_coverage(candidate_items, job_items, broader)
        languages = compare_languages(candidate_languages or set(), job_items, result)
        groups = _job_groups([item for item in job_items if item.skill_type in JOB_ASSESSED_TYPES])
        not_needed = _not_needed(candidate_items, groups) if with_profile else []
        areas = self.repository.esco_areas(
            {group.concept_id for group in groups if group.concept_id is not None}
            | {item.concept_id for item in not_needed if item.concept_id is not None})
        concept_of = {group.label: group.concept_id for group in groups}
        for entries in (result.matched_required, result.matched_preferred, result.partial_required,
                        result.partial_preferred, result.missing_required, result.missing_preferred):
            for entry in entries:
                entry["esco_area"] = _area(areas, concept_of.get(entry["label"]))
        extra = {"not_needed": [{"label": item.concept_label or item.name, "esco_area": _area(areas, item.concept_id)}
                                for item in not_needed]} if with_profile else {}
        return {
            **extra,
            "job_id": job.id,
            "job": job,
            "matched_required": result.matched_required,
            "matched_preferred": result.matched_preferred,
            "missing_required": result.missing_required,
            "missing_preferred": result.missing_preferred,
            "partial_required": result.partial_required,
            "partial_preferred": result.partial_preferred,
            "candidate_skill_count": result.candidate_skill_count,
            "job_skill_count": result.required_total + result.preferred_total,
            "explanation": build_explanation(result) + _language_line(languages),
            "coverage_basis": ("required" if result.required_total else
                               "mentioned" if result.preferred_total else "none"),
            "not_assessed_required": result.not_assessed_required,
            "not_assessed_preferred": result.not_assessed_preferred,
            "languages": languages,
        }
