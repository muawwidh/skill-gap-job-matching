"""In-memory index of active taxonomy concepts for linking.

Must rank exactly like `TaxonomyLinker.rank_with_top_uniqueness`. It holds plain data, so
linking does not load every concept into the session.
"""
from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass
from uuid import UUID

from rapidfuzz import process
from rapidfuzz.fuzz import ratio
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.taxonomy.linker import RankedConcept
from app.taxonomy.normalization import normalize_taxonomy_text


@dataclass(frozen=True)
class IndexedConcept:
    """The concept fields linking needs; stands in for `TaxonomyConcept`."""

    id: UUID
    taxonomy_version_id: UUID
    preferred_label: str
    normalized_label: str


class ConceptIndex:
    def __init__(self, concepts: list[IndexedConcept], alternatives: dict[UUID, set[str]],
                 fuzzy_threshold: float = 0.70, max_candidates: int = 5, cache_size: int = 50_000,
                 acronym_labels: dict[UUID, set[str]] | None = None) -> None:
        self.concepts = concepts
        self.fuzzy_threshold = fuzzy_threshold
        self.max_candidates = max_candidates
        self._preferred: dict[str, list[int]] = {}
        self._alternative: dict[str, list[int]] = {}
        label_owners: dict[str, list[int]] = {}
        for position, concept in enumerate(concepts):
            self._preferred.setdefault(concept.normalized_label, []).append(position)
            labels = alternatives.get(concept.id, set())
            for label in labels:
                self._alternative.setdefault(label, []).append(position)
            for label in {concept.normalized_label, *labels}:
                label_owners.setdefault(label, []).append(position)
        # Case is kept for the case-sensitive acronym lookup.
        from app.nlp.job_rules_v4 import is_short_acronym

        self._acronyms: dict[str, list[tuple[int, bool]]] = {}
        for position, concept in enumerate(concepts):
            if is_short_acronym(concept.preferred_label):
                self._acronyms.setdefault(concept.preferred_label.strip(), []).append((position, True))
            for label in (acronym_labels or {}).get(concept.id, ()):
                if is_short_acronym(label) and label.strip() != concept.preferred_label.strip():
                    self._acronyms.setdefault(label.strip(), []).append((position, False))
        self._choices = list(label_owners)
        self._owners = [label_owners[label] for label in self._choices]
        self._cache: OrderedDict[str, tuple[list[RankedConcept], bool]] = OrderedDict()
        self._cache_size = cache_size
        self._cache_lock = threading.Lock()

    def __len__(self) -> int:
        return len(self.concepts)

    def rank_with_top_uniqueness(self, text: str) -> tuple[list[RankedConcept], bool]:
        normalized = normalize_taxonomy_text(text)
        if not normalized:
            return [], False
        with self._cache_lock:
            cached = self._cache.get(normalized)
            if cached is not None:
                self._cache.move_to_end(normalized)
                return list(cached[0]), cached[1]
        result = self._rank(normalized)
        with self._cache_lock:
            self._cache[normalized] = result
            if len(self._cache) > self._cache_size:
                self._cache.popitem(last=False)
        return list(result[0]), result[1]

    def rank_acronym(self, raw_text: str) -> list[RankedConcept]:
        """Concepts with a label spelled exactly like the acronym (case-sensitive)."""
        matches = [RankedConcept(self.concepts[position], "exact_preferred" if preferred else "exact_alternative",
                                 1.0 if preferred else 0.98)
                   for position, preferred in self._acronyms.get(raw_text.strip(), ())]
        matches.sort(key=lambda item: (-item.confidence, item.concept.preferred_label.casefold(),
                                       str(item.concept.taxonomy_version_id), str(item.concept.id)))
        return matches[: self.max_candidates]

    def _rank(self, normalized: str) -> tuple[list[RankedConcept], bool]:
        best: dict[int, RankedConcept] = {}
        for position in self._preferred.get(normalized, ()):
            best[position] = RankedConcept(self.concepts[position], "exact_preferred", 1.0)
        for position in self._alternative.get(normalized, ()):
            if position not in best:
                best[position] = RankedConcept(self.concepts[position], "exact_alternative", 0.98)
        fuzzy: dict[int, float] = {}
        for _, score, choice_position in process.extract(normalized, self._choices, scorer=ratio, processor=None,
                                                         score_cutoff=self.fuzzy_threshold * 100, limit=None):
            for position in self._owners[choice_position]:
                if position not in best and score > fuzzy.get(position, -1.0):
                    fuzzy[position] = score
        for position, score in fuzzy.items():
            # Same arithmetic and threshold as `TaxonomyLinker`.
            fuzzy_score = score / 100
            if fuzzy_score < self.fuzzy_threshold:
                continue
            best[position] = RankedConcept(self.concepts[position], "fuzzy", round(fuzzy_score * 0.94, 4))
        matches = sorted(best.values(), key=lambda item: (
            -item.confidence, item.concept.preferred_label.casefold(),
            str(item.concept.taxonomy_version_id), str(item.concept.id)))
        unique_top = bool(matches) and sum(item.confidence == matches[0].confidence for item in matches) == 1
        return matches[: self.max_candidates], unique_top


_index_lock = threading.Lock()
_cached: tuple[tuple, ConceptIndex] | None = None


def _fingerprint(db: Session) -> tuple:
    from app.db.models import TaxonomyConcept, TaxonomyLabel, TaxonomyVersion

    versions = tuple(db.execute(select(TaxonomyVersion.id, TaxonomyVersion.updated_at)
                                .where(TaxonomyVersion.status == "active").order_by(TaxonomyVersion.id)).all())
    active = select(TaxonomyVersion.id).where(TaxonomyVersion.status == "active")
    concepts = db.scalar(select(func.count()).select_from(TaxonomyConcept)
                         .where(TaxonomyConcept.taxonomy_version_id.in_(active)))
    labels = db.scalar(select(func.count()).select_from(TaxonomyLabel).join(TaxonomyConcept)
                       .where(TaxonomyConcept.taxonomy_version_id.in_(active)))
    return versions, concepts, labels


def _build(db: Session) -> ConceptIndex:
    from app.db.models import TaxonomyConcept, TaxonomyLabel, TaxonomyVersion

    active = select(TaxonomyVersion.id).where(TaxonomyVersion.status == "active")
    concepts = [IndexedConcept(*row) for row in db.execute(
        select(TaxonomyConcept.id, TaxonomyConcept.taxonomy_version_id, TaxonomyConcept.preferred_label,
               TaxonomyConcept.normalized_label)
        .where(TaxonomyConcept.taxonomy_version_id.in_(active)).order_by(TaxonomyConcept.id))]
    from app.nlp.job_rules_v4 import is_short_acronym

    alternatives: dict[UUID, set[str]] = {}
    acronym_labels: dict[UUID, set[str]] = {}
    for concept_id, label, raw_label in db.execute(
            select(TaxonomyLabel.concept_id, TaxonomyLabel.normalized_label, TaxonomyLabel.label).join(TaxonomyConcept)
            .where(TaxonomyConcept.taxonomy_version_id.in_(active))):
        alternatives.setdefault(concept_id, set()).add(label)
        if is_short_acronym(raw_label):
            acronym_labels.setdefault(concept_id, set()).add(raw_label)
    return ConceptIndex(concepts, alternatives, acronym_labels=acronym_labels)


def active_concept_index(db: Session) -> ConceptIndex:
    """The index of active concepts, rebuilt only when the active taxonomy changed."""
    global _cached
    fingerprint = _fingerprint(db)
    with _index_lock:
        if _cached is not None and _cached[0] == fingerprint:
            return _cached[1]
        index = _build(db)
        _cached = (fingerprint, index)
        return index


def clear_concept_index_cache() -> None:
    global _cached
    with _index_lock:
        _cached = None
