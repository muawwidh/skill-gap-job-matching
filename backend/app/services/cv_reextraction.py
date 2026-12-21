"""Add CV extraction v4.1 items to existing CVs.

New items are pending; existing items, decisions and evaluation profiles are not changed.
"""
import argparse
import json
import random
import sys
from collections import Counter
from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import CandidateProfile, CandidateSkill, CvDocument, ExtractedCandidateTerm
from app.nlp.skill_extractor import CV_EXTRACTION_V41, ExtractedTerm, SkillExtractor
from app.repositories.taxonomy_repository import EVALUATION_PROFILE_SOURCE
from app.services.section_detection_service import SectionDetectionService

CV_V41_TAG = f"@{CV_EXTRACTION_V41}"


def build_cv_extractor(db: Session, version: str | None = None) -> SkillExtractor:
    """Build the CV extractor for CV_EXTRACTION_VERSION."""
    from app.core.config import settings
    from app.services.job_service import load_esco_vocabulary, load_list_vocabulary

    version = version or settings.CV_EXTRACTION_VERSION
    if version == "v4.1":
        version = CV_EXTRACTION_V41
    if version != CV_EXTRACTION_V41:
        return SkillExtractor()
    extractor = SkillExtractor(esco_vocabulary=load_esco_vocabulary(db), cv_version=version)
    extractor._list_vocabulary = load_list_vocabulary(db, extractor)
    return extractor


@dataclass
class CvPlan:
    document: CvDocument
    current_skills: int
    new_terms: list[ExtractedTerm] = field(default_factory=list)
    # New items removed by the CV guards, as (term, guard).
    guarded: list[tuple[ExtractedTerm, str]] = field(default_factory=list)


def new_items(terms: list[ExtractedTerm], known_names: set[str]) -> list[ExtractedTerm]:
    """Additions whose name the profile does not have yet, one per name."""
    seen = set(known_names)
    added = []
    for term in terms:
        if CV_V41_TAG not in term.extraction_method or term.normalized_text in seen:
            continue
        seen.add(term.normalized_text)
        added.append(term)
    return added


def plan(db: Session, extractor: SkillExtractor) -> list[CvPlan]:
    """List the items v4.1 would add to each CV, without writing."""
    detector = SectionDetectionService()
    profiles = list(db.scalars(select(CandidateProfile).where(
        CandidateProfile.source != EVALUATION_PROFILE_SOURCE).order_by(CandidateProfile.created_at,
                                                                       CandidateProfile.id)))
    plans = []
    for profile in profiles:
        names = set(db.scalars(select(CandidateSkill.normalized_text).where(
            CandidateSkill.candidate_profile_id == profile.id)))
        documents = db.scalars(select(CvDocument).where(CvDocument.candidate_profile_id == profile.id)
                               .order_by(CvDocument.created_at, CvDocument.id))
        for document in documents:
            if document.status != "processed" or not document.cleaned_text:
                continue
            current = db.scalar(select(func.count(CandidateSkill.id)).join(
                ExtractedCandidateTerm, CandidateSkill.extracted_term_id == ExtractedCandidateTerm.id).where(
                ExtractedCandidateTerm.cv_document_id == document.id))
            extractor.cv_guard_removed = []
            terms = extractor.extract_from_sections(detector.detect(document.cleaned_text), document.cleaned_text,
                                                    "candidate")
            added = new_items(terms, names)
            guarded = [(term, guard) for term, guard in extractor.cv_guard_removed if term.normalized_text not in names]
            names.update(term.normalized_text for term in added)
            plans.append(CvPlan(document, current, added, guarded))
    return plans


def apply(db: Session, plans: list[CvPlan]) -> dict:
    """Add the planned items as pending skills and link them."""
    from app.repositories.retrieval_repository import RetrievalRepository
    from app.services.taxonomy_service import TaxonomyService

    added, profiles = 0, set()
    for item in plans:
        if not item.new_terms:
            continue
        document = item.document
        term_ids = []
        for term in item.new_terms:
            row = ExtractedCandidateTerm(
                cv_document_id=document.id, raw_text=term.raw_text, normalized_text=term.normalized_text,
                term_type=term.term_type, source_section=term.source_section,
                evidence_sentence=term.evidence_sentence, extraction_method=term.extraction_method,
                confidence_score=term.confidence_score, start_char=term.start_char, end_char=term.end_char)
            db.add(row)
            db.flush()
            term_ids.append(row.id)
            db.add(CandidateSkill(
                candidate_profile_id=document.candidate_profile_id, extracted_term_id=row.id,
                raw_text=term.raw_text, normalized_text=term.normalized_text, skill_type=term.term_type,
                evidence_sentence=term.evidence_sentence, confidence_score=term.confidence_score,
                review_status="pending"))
        db.flush()
        TaxonomyService(db).link_document_if_taxonomy_available("candidate", document.id, term_ids=set(term_ids))
        RetrievalRepository(db).invalidate_profile(document.candidate_profile_id)
        added += len(term_ids)
        profiles.add(document.candidate_profile_id)
    return {"added_items": added, "profiles_changed": len(profiles)}


def summary(plans: list[CvPlan], examples: int = 20, seed: int = 20261130) -> dict:
    rows = []
    for index, item in enumerate(plans, start=1):
        rows.append({"cv": index, "document_id": str(item.document.id), "current_skills": item.current_skills,
                     "new_items": len(item.new_terms),
                     "by_method": dict(Counter(t.extraction_method.split("@")[0] for t in item.new_terms))})
    pool = [(index, term) for index, item in enumerate(plans, start=1) for term in item.new_terms]
    sample = random.Random(seed).sample(pool, min(examples, len(pool)))
    removed = [{"cv": index, "term": term.normalized_text, "guard": guard, "section": term.source_section,
                "evidence": term.evidence_sentence}
               for index, item in enumerate(plans, start=1) for term, guard in item.guarded]
    items = [{"cv": index, "term": term.normalized_text, "type": term.term_type, "section": term.source_section,
              "method": term.extraction_method.split("@")[0]} for index, term in pool]
    return {"cvs": rows, "total_new": len(pool), "guard_removed": removed, "items": items,
            "examples": [{"cv": index, "term": term.normalized_text, "type": term.term_type,
                          "method": term.extraction_method.split("@")[0], "section": term.source_section,
                          "evidence": term.evidence_sentence} for index, term in sample]}


def main(argv: list[str] | None = None) -> int:
    from app.db.session import SessionLocal

    parser = argparse.ArgumentParser(prog="python -m app.services.cv_reextraction")
    parser.add_argument("command", choices=("plan", "apply"))
    parser.add_argument("--examples", type=int, default=20)
    parser.add_argument("--seed", type=int, default=20261130)
    args = parser.parse_args(argv)
    with SessionLocal() as db:
        plans = plan(db, build_cv_extractor(db, CV_EXTRACTION_V41))
        report = summary(plans, args.examples, args.seed)
        if args.command == "plan":
            db.rollback()
        else:
            report["applied"] = apply(db, plans)
            db.commit()
    json.dump(report, sys.stdout, indent=2, ensure_ascii=False)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
