"""Rejected term -> concept pairs.

A staff rejection applies to every occurrence of the term, except in evaluation jobs and
profiles, which are frozen.
"""
from __future__ import annotations

import argparse
import json
from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.db.models import TaxonomyConcept, TaxonomyLinkCandidate
from app.repositories.taxonomy_repository import TaxonomyRepository

RULE_ACTION = "rejected_by_rule"


@dataclass
class PairResult:
    normalized_text: str
    concept_external_id: str
    concept_label: str
    links_removed: int = 0
    suggestions_rejected: int = 0
    terms: set[tuple[str, UUID]] = field(default_factory=set)

    def as_dict(self) -> dict:
        return {"term": self.normalized_text, "concept": self.concept_label,
                "concept_external_id": self.concept_external_id, "links_removed": self.links_removed,
                "suggestions_rejected": self.suggestions_rejected, "terms": len(self.terms)}


def _open_candidates(db: Session, key: str, external_id: str) -> list[TaxonomyLinkCandidate]:
    sets = TaxonomyRepository._term_sets()
    frozen = or_(sets["evaluation_jobs"], sets["evaluation_profiles"])
    rows = db.scalars(select(TaxonomyLinkCandidate).join(
        TaxonomyConcept, TaxonomyConcept.id == TaxonomyLinkCandidate.concept_id).where(
        TaxonomyConcept.external_id == external_id, TaxonomyLinkCandidate.review_status != "rejected",
        ~frozen).order_by(TaxonomyLinkCandidate.term_source, TaxonomyLinkCandidate.extracted_term_id,
                                TaxonomyLinkCandidate.id))
    return [row for row in rows if TaxonomyRepository.pair_key(row.normalized_text) == key]


def apply_pair(db: Session, key: str, external_id: str, label: str, actor_id: UUID | None,
               dry_run: bool = False) -> PairResult:
    """Apply one rejected pair to existing suggestions and links; does not commit."""
    from app.repositories.retrieval_repository import RetrievalRepository
    from app.services.taxonomy_service import TaxonomyService

    repository = TaxonomyRepository(db)
    service = TaxonomyService(db)
    result = PairResult(key, external_id, label)
    for candidate in _open_candidates(db, key, external_id):
        repository.lock_term(candidate.term_source, candidate.extracted_term_id)
        selected = repository.selected_link(candidate.term_source, candidate.extracted_term_id)
        removes_link = bool(selected and (selected.link_candidate_id == candidate.id or (
            selected.link_candidate_id is None and selected.concept_id == candidate.concept_id)))
        result.links_removed += int(removes_link)
        result.suggestions_rejected += int(not removes_link)
        result.terms.add((candidate.term_source, candidate.extracted_term_id))
        if dry_run:
            continue
        before = service._review_snapshot(candidate.term_source, candidate.extracted_term_id)
        repository.reject_candidate(candidate, actor_id)
        after = service._review_snapshot(candidate.term_source, candidate.extracted_term_id)
        repository.record_review(candidate, RULE_ACTION, actor_id, before, after)
        if removes_link:
            RetrievalRepository(db).invalidate_term(candidate.term_source, candidate.extracted_term_id)
    return result


def seed(db: Session, exclude: set[tuple[str, str]], dry_run: bool = False) -> dict:
    """Store a pair for every earlier rejection, except the excluded pairs."""
    repository = TaxonomyRepository(db)
    pairs: dict[tuple[str, str], dict] = {}
    skipped: dict[tuple[str, str], dict] = {}
    rows = db.scalars(select(TaxonomyLinkCandidate).where(TaxonomyLinkCandidate.review_status == "rejected")
                      .order_by(TaxonomyLinkCandidate.reviewed_at, TaxonomyLinkCandidate.id))
    for row in rows:
        pair = (repository.pair_key(row.normalized_text), row.concept.external_id)
        target = skipped if pair in exclude else pairs
        entry = target.setdefault(pair, {"term": pair[0], "concept": row.concept.preferred_label,
                                         "concept_external_id": pair[1], "rejections": 0, "concept_obj": row.concept,
                                         "reviewer": row.reviewed_by})
        entry["rejections"] += 1
    created = 0
    for entry in pairs.values():
        if not dry_run and repository.add_rejected_pair(entry["term"], entry["concept_obj"], "seed", entry["reviewer"]):
            created += 1
    clean = lambda items: [{k: v for k, v in item.items() if k not in {"concept_obj", "reviewer"}} for item in items]
    return {"dry_run": dry_run, "pairs": clean(pairs.values()), "excluded": clean(skipped.values()),
            "created": created}


def apply_all(db: Session, dry_run: bool = False) -> dict:
    """Apply every stored pair to existing suggestions and links."""
    results = [apply_pair(db, pair.normalized_text, pair.concept_external_id, pair.concept_label, None, dry_run)
               for pair in TaxonomyRepository(db).rejected_pairs()]
    terms = {term for result in results for term in result.terms}
    return {"dry_run": dry_run, "pairs": [result.as_dict() for result in results],
            "links_removed": sum(result.links_removed for result in results),
            "suggestions_rejected": sum(result.suggestions_rejected for result in results),
            "terms": len(terms),
            "candidate_terms": sum(1 for source, _ in terms if source == "candidate"),
            "job_terms": sum(1 for source, _ in terms if source == "job")}


def _exclusion(value: str) -> tuple[str, str]:
    text, _, external_id = value.partition("=")
    if not text or not external_id:
        raise argparse.ArgumentTypeError("use TEXT=EXTERNAL_ID")
    return TaxonomyRepository.pair_key(text), external_id


def main() -> None:
    from app.db.session import SessionLocal

    parser = argparse.ArgumentParser(description="Store and apply term -> concept pairs rejected in taxonomy review")
    sub = parser.add_subparsers(dest="command", required=True)
    seeding = sub.add_parser("seed", help="Store pairs from the existing rejections")
    seeding.add_argument("--exclude", type=_exclusion, action="append", default=[])
    seeding.add_argument("--dry-run", action="store_true")
    applying = sub.add_parser("apply", help="Apply stored pairs to existing non-evaluation terms")
    applying.add_argument("--dry-run", action="store_true")
    sub.add_parser("list")
    args = parser.parse_args()
    with SessionLocal() as db:
        if args.command == "seed":
            output = seed(db, set(args.exclude), args.dry_run)
        elif args.command == "apply":
            output = apply_all(db, args.dry_run)
        else:
            output = [{"term": pair.normalized_text, "concept": pair.concept_label,
                       "concept_external_id": pair.concept_external_id, "origin": pair.origin}
                      for pair in TaxonomyRepository(db).rejected_pairs()]
        if isinstance(output, dict) and output.get("dry_run"):
            db.rollback()
        else:
            db.commit()
    print(json.dumps(output, indent=1, sort_keys=True, default=str))


if __name__ == "__main__":
    main()
