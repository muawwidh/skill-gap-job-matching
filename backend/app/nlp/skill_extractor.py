from collections.abc import Iterable
from dataclasses import dataclass
import json
from pathlib import Path
import re

from app.taxonomy.normalization import normalize_taxonomy_text


EXTRACTION_CONTRACT_VERSION = "v2"
JOB_EXTRACTION_CONTRACT_VERSION = "v3"
JOB_EXTRACTION_V4 = "v4"
# v4 rules, but a list item is kept only if the list vocabulary knows it.
JOB_EXTRACTION_V41 = "v4.1"
JOB_EXTRACTION_VERSIONS = (JOB_EXTRACTION_CONTRACT_VERSION, JOB_EXTRACTION_V4, JOB_EXTRACTION_V41)
# v2 rules plus ESCO labels and known list items, never from education sections or degree lines.
CV_EXTRACTION_V41 = "cv-v4.1"
CV_EXTRACTION_VERSIONS = (EXTRACTION_CONTRACT_VERSION, CV_EXTRACTION_V41)
CV_NO_VOCABULARY_SECTIONS = frozenset({"education"})
CV_LIST_SECTIONS = frozenset({"skills", "projects", "work_experience", "summary", "certifications", "full_text"})
# In prose, generic lower-case verb phrases ("analyze issues") match ESCO skills but say nothing
# specific. A CV without headings is one "full_text" block of prose.
CV_PROSE_SECTIONS = frozenset({"work_experience", "summary", "projects", "full_text"})
GENERIC_OBJECTS = frozenset({
    "issue", "issues", "problem", "problems", "system", "systems", "task", "tasks", "information", "data",
    "result", "results", "output", "outputs", "work", "activities", "activity", "operations", "processes",
    "process", "requirements", "needs", "solutions", "documents", "documentation", "situations", "procedures",
    "instructions", "things", "matters", "questions", "requests"})
GUARD_PROSE_VERB_PHRASE = "prose_verb_phrase"
# "Database" in "Database Management" is part of a longer name. Names ESCO writes with
# capitals ("ETL Fundamentals") are kept.
GUARD_TITLE_CASE_CONTINUATION = "title_case_continuation"
# Evidence with contact details would copy them into the skill.
GUARD_CONTACT_LINE = "contact_line"
_TITLE_CASE_NEXT = re.compile(r"[ \t]+[A-Z][a-z]+\b")
_DEGREE_LINE = re.compile(
    r"\b(?:bachelor|master|msc|bsc|m\.sc|b\.sc|beng|meng|b\.eng|m\.eng|mba|phd|doctorate|diploma|degree|"
    r"university|universit[yä]t|college|faculty|school|gymnasium|graduated|major|minor|coursework|thesis)\b",
    re.I)

_EXPERIENCE_V2 = r"\b\d+\+?\s+(?:years?|yrs?)\s+(?:of\s+)?experience\b"
# Ranges ("3-5", "1 to 3"), "3+ years", and up to three words before "experience".
_EXPERIENCE_V3 = (
    r"\b\d+(?:\s*(?:-|–|to)\s*\d+)?\+?\s*(?:years?|yrs?)['’]?\s+(?:of\s+)?"
    r"(?:[a-z-]+\s+){0,3}?experience\b"
)
_NUMBER = r"(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten)"
# Also number words, up to six words before "experience", and "experience of at least 3 years".
_EXPERIENCE_V4 = (
    rf"\b{_NUMBER}(?:\s*(?:-|–|to)\s*{_NUMBER})?\+?\s*(?:years?|yrs?)['’]?\s+(?:of\s+)?"
    r"(?:[\w&/+'’-]+,?\s+){0,6}?experience\b"
    rf"|\bexperience\s+of\s+(?:at\s+least\s+)?{_NUMBER}\+?\s*(?:years?|yrs?)\b"
)
# Only as a degree, so "Scrum Master" and "master data" do not match.
_QUALIFICATION_V3 = r"\b(?:bachelor|master|msc|bsc|phd|doctorate)\b(?:['’]s)?(?:\s+degree)?"
_QUALIFICATION_V4 = (
    r"\b(?:bachelor|master)(?:['’]?s\b(?:\s+degree)?|(?=\s+(?:degree|of|in)\b)(?:\s+degree)?)"
    r"|\b(?:msc|bsc|phd|doctorate)\b"
)
ESCO_DIGITAL_SCHEME = "http://data.europa.eu/esco/concept-scheme/6c930acd-c104-4ece-acf7-f44fd7333036"
ESCO_VOCABULARY_FILTER = "o7"
_ESCO_TOKEN = re.compile(r"[A-Za-z0-9+#.]+")


@dataclass(frozen=True)
class SkillDictionaryEntry:
    label: str
    term_type: str
    aliases: tuple[str, ...]


@dataclass(frozen=True)
class ExtractedTerm:
    raw_text: str
    normalized_text: str
    term_type: str
    source_section: str
    evidence_sentence: str
    extraction_method: str
    confidence_score: float
    start_char: int
    end_char: int
    requirement_type: str = "unknown"


class SkillDictionary:
    def __init__(self, entries: list[SkillDictionaryEntry]) -> None:
        self.entries = entries

    @classmethod
    def from_json(cls, path: Path) -> "SkillDictionary":
        with path.open("r", encoding="utf-8") as stream:
            raw_entries = json.load(stream)
        return cls(
            [
                SkillDictionaryEntry(
                    label=item["label"],
                    term_type=item.get("type", "skill"),
                    aliases=tuple(
                        sorted({item["label"].lower(), *item.get("aliases", [])}, key=lambda value: (value.casefold(), value))
                    ),
                )
                for item in raw_entries
            ]
        )


@dataclass(frozen=True)
class EscoConceptLabels:
    concept_type: str  # "skill" or "knowledge"
    reuse_level: str
    digital: bool
    labels: tuple[str, ...]


@dataclass(frozen=True)
class _VocabularyEntry:
    term_type: str
    cased_forms: frozenset[str]


class EscoVocabulary:
    """ESCO skill/knowledge labels the job extractor may match.

    Labels outside the digital collection need at least two words and a non-transversal concept.
    One-word labels with capitals ("Python", "LESS") match only as published.
    """

    MAX_TOKENS = 8

    def __init__(self, entries: dict[str, _VocabularyEntry], version: str) -> None:
        self.entries = entries
        self.version = version

    @classmethod
    def from_concepts(cls, concepts: Iterable[EscoConceptLabels], version: str) -> "EscoVocabulary":
        forms: dict[str, set[str]] = {}
        allowed: dict[str, set[str]] = {}
        for concept in concepts:
            for label in concept.labels:
                key = normalize_taxonomy_text(label)
                if not key:
                    continue
                if " " not in key:
                    forms.setdefault(key, set()).add(label.strip())
                multi_word = " " in key
                if concept.digital or (multi_word and concept.reuse_level != "transversal"):
                    if not multi_word and len(key) < 2:
                        continue
                    allowed.setdefault(key, set()).add(concept.concept_type)
        entries = {
            key: _VocabularyEntry(
                term_type="skill" if "skill" in types else "domain_knowledge",
                cased_forms=frozenset(f for f in forms.get(key, ()) if f != f.lower()) if " " not in key else frozenset(),
            )
            for key, types in allowed.items()
        }
        return cls(entries, version)

    def find(self, text: str) -> list[tuple[int, int, str, str]]:
        """Longest non-overlapping matches per line, as (start, end, label, term_type)."""
        found: list[tuple[int, int, str, str]] = []
        for line in re.finditer(r"[^\n]+", text):
            tokens = []
            for match in _ESCO_TOKEN.finditer(line.group(0)):
                value = match.group(0).rstrip(".")
                if value:
                    start = line.start() + match.start()
                    tokens.append((value, start, start + len(value)))
            index = 0
            while index < len(tokens):
                for size in range(min(self.MAX_TOKENS, len(tokens) - index), 0, -1):
                    key = " ".join(token[0].lower() for token in tokens[index:index + size])
                    entry = self.entries.get(key)
                    if entry and (size > 1 or not entry.cased_forms or tokens[index][0] in entry.cased_forms):
                        found.append((tokens[index][1], tokens[index + size - 1][2], key, entry.term_type))
                        index += size
                        break
                else:
                    index += 1
        return found


def _generic_verb_phrase(raw_text: str) -> bool:
    words = raw_text.split()
    return (len(words) >= 2 and words[0].islower() and not words[0].endswith("ing")
            and all(word.casefold() in GENERIC_OBJECTS for word in words[1:]))


class SkillExtractor:
    def __init__(
        self,
        dictionary: SkillDictionary | None = None,
        esco_vocabulary: EscoVocabulary | None = None,
        job_version: str = JOB_EXTRACTION_CONTRACT_VERSION,
        list_vocabulary=None,
        cv_version: str = EXTRACTION_CONTRACT_VERSION,
    ) -> None:
        if job_version not in JOB_EXTRACTION_VERSIONS:
            raise ValueError(f"Unknown job extraction version {job_version!r}.")
        if cv_version not in CV_EXTRACTION_VERSIONS:
            raise ValueError(f"Unknown CV extraction version {cv_version!r}.")
        self.job_version = job_version
        self.cv_version = cv_version
        # Items removed by the guards, as (term, guard); for reports only.
        self.cv_guard_removed: list[tuple[ExtractedTerm, str]] = []
        dictionary_path = Path(__file__).resolve().with_name("skill_dictionary.json")
        self.dictionary = dictionary or SkillDictionary.from_json(dictionary_path)
        self.esco_vocabulary = esco_vocabulary
        self._list_vocabulary = list_vocabulary
        self.spacy_nlp = None
        self.spacy_matcher = None
        self._configure_spacy_matcher()

    def extract_from_sections(
        self,
        sections: list,
        full_text: str,
        document_kind: str,
    ) -> list[ExtractedTerm]:
        terms: list[ExtractedTerm] = []
        version = self.job_version if document_kind == "job" else EXTRACTION_CONTRACT_VERSION
        v4 = document_kind == "job" and version in (JOB_EXTRACTION_V4, JOB_EXTRACTION_V41)
        # v4.1 changes only the list rule; the other rules keep their v4 method names.
        version = JOB_EXTRACTION_V4 if version == JOB_EXTRACTION_V41 else version
        for section in sections:
            section_offset = self._section_offset(full_text, section.content, section.start_char)
            requirement_type = self._requirement_type(section.section_type, document_kind)
            dictionary_terms = self._extract_dictionary_terms(
                section.content,
                section.section_type,
                section_offset,
                requirement_type,
                version,
            )
            section_terms = list(dictionary_terms)
            section_terms.extend(
                self._extract_regex_terms(
                    section.content,
                    section.section_type,
                    section_offset,
                    requirement_type,
                    version,
                )
            )
            if document_kind == "job" and self.esco_vocabulary is not None:
                section_terms.extend(
                    self._extract_esco_terms(
                        section.content, section.section_type, section_offset, requirement_type, dictionary_terms,
                        version,
                    )
                )
            if v4:
                section_terms = self._apply_v4_rules(section, section_offset, requirement_type, section_terms)
            elif document_kind != "job":
                section_terms.extend(self._cv_language_terms(section, section_offset, requirement_type))
                if self.cv_version == CV_EXTRACTION_V41:
                    section_terms.extend(self._cv_v41_terms(section, section_offset, requirement_type,
                                                            dictionary_terms, section_terms))
            terms.extend(section_terms)
        return self._deduplicate(terms)

    @property
    def list_vocabulary(self):
        """Vocabulary for v4.1 list items; the curated dictionary unless one was given."""
        if self._list_vocabulary is None:
            from app.nlp.job_rules_v4 import ListVocabulary

            self._list_vocabulary = ListVocabulary.build(dictionary=self.dictionary_aliases())
        return self._list_vocabulary

    def dictionary_aliases(self) -> list[tuple[str, str]]:
        return [(alias, entry.term_type) for entry in self.dictionary.entries for alias in entry.aliases]

    def _v4_term(self, text: str, span, term_type: str, method: str, confidence: float, source_section: str,
                 section_offset: int, requirement_type: str, version: str = JOB_EXTRACTION_V4) -> ExtractedTerm:
        return ExtractedTerm(
            raw_text=span.text,
            normalized_text=span.normalized,
            term_type=term_type,
            source_section=source_section,
            evidence_sentence=self._evidence_sentence(text, span.start, span.end),
            extraction_method=f"{method}@{version}",
            confidence_score=confidence,
            start_char=section_offset + span.start,
            end_char=section_offset + span.end,
            requirement_type=requirement_type,
        )

    def _cv_language_terms(self, section, section_offset: int, requirement_type: str) -> list[ExtractedTerm]:
        from app.nlp import job_rules_v4 as rules

        return [self._v4_term(section.content, span, "language", "language_rule", 0.85, section.section_type,
                              section_offset, requirement_type)
                for span in rules.language_terms(section.content, cv=True)]

    def _cv_v41_terms(self, section, section_offset: int, requirement_type: str,
                      dictionary_terms: list[ExtractedTerm], taken_terms: list[ExtractedTerm]) -> list[ExtractedTerm]:
        # Degree names are not skills, so education sections and degree lines are skipped.
        from app.nlp import job_rules_v4 as rules

        text, kind = section.content, section.section_type
        if kind in CV_NO_VOCABULARY_SECTIONS:
            return []
        added: list[ExtractedTerm] = []
        if self.esco_vocabulary is not None:
            added.extend(self._extract_esco_terms(text, kind, section_offset, requirement_type, dictionary_terms,
                                                  CV_EXTRACTION_V41))
        if kind in CV_LIST_SECTIONS:
            taken = [(t.start_char - section_offset, t.end_char - section_offset) for t in [*taken_terms, *added]]
            for span in rules.list_items(text):
                if any(span.start < end and start < span.end for start, end in taken):
                    continue
                if rules.names_a_language(span.text):
                    continue
                hit = self.list_vocabulary.match(span.text)
                if hit is None:
                    continue
                added.append(self._v4_term(text, span, hit.term_type, "list_item", 0.7, kind, section_offset,
                                           requirement_type, CV_EXTRACTION_V41))
        kept = []
        for term in added:
            start, end = term.start_char - section_offset, term.end_char - section_offset
            line_start = text.rfind("\n", 0, start) + 1
            line_end = text.find("\n", end)
            line = text[line_start:line_end if line_end != -1 else len(text)]
            if _DEGREE_LINE.search(line):
                continue
            if rules.is_contact_line(term.evidence_sentence):
                self.cv_guard_removed.append((term, GUARD_CONTACT_LINE))
                continue
            if rules.is_stoplisted(term.normalized_text) or rules.in_eeo_or_benefits_sentence(text, start, end):
                continue
            guard = self._cv_guard(term, text, start, end, kind)
            if guard:
                self.cv_guard_removed.append((term, guard))
                continue
            kept.append(term)
        return kept

    def _cv_guard(self, term: ExtractedTerm, text: str, start: int, end: int, section_type: str) -> str | None:
        if not term.extraction_method.startswith("esco_vocabulary@"):
            return None
        one_word = " " not in term.normalized_text
        if section_type in CV_PROSE_SECTIONS and term.term_type == "skill" and _generic_verb_phrase(term.raw_text):
            return GUARD_PROSE_VERB_PHRASE
        if one_word and _TITLE_CASE_NEXT.match(text, end) and term.raw_text[:1].isupper():
            entry = self.esco_vocabulary.entries.get(term.normalized_text) if self.esco_vocabulary else None
            if entry is not None and not entry.cased_forms:
                return GUARD_TITLE_CASE_CONTINUATION
        return None

    def _apply_v4_rules(self, section, section_offset: int, requirement_type: str,
                        terms: list[ExtractedTerm]) -> list[ExtractedTerm]:
        from app.nlp import job_rules_v4 as rules

        text, kind = section.content, section.section_type
        terms = list(terms)
        for span in rules.language_terms(text):
            terms.append(self._v4_term(text, span, "language", "language_rule", 0.85, kind, section_offset,
                                       requirement_type))
        for span in rules.certification_terms(text):
            terms.append(self._v4_term(text, span, "certification", "certification_rule", 0.8, kind,
                                       section_offset, requirement_type))
        if kind in rules.LIST_SECTIONS:
            taken = [(term.start_char - section_offset, term.end_char - section_offset) for term in terms]
            for span in rules.list_items(text):
                if any(start <= span.start and span.end <= end for start, end in taken):
                    continue
                if any(span.start < end and start < span.end and (end - start) >= (span.end - span.start)
                       for start, end in taken):
                    continue
                if self.job_version == JOB_EXTRACTION_V41:
                    if rules.names_a_language(span.text):
                        continue  # handled by the language rule
                    hit = self.list_vocabulary.match(span.text)
                    if hit is None:
                        continue
                    terms.append(self._v4_term(text, span, hit.term_type, "list_item", 0.7, kind, section_offset,
                                               requirement_type, JOB_EXTRACTION_V41))
                    continue
                terms.append(self._v4_term(text, span, "skill", "list_item", 0.6, kind, section_offset,
                                           requirement_type))
        kept = []
        for term in terms:
            if rules.is_stoplisted(term.normalized_text):
                continue
            start, end = term.start_char - section_offset, term.end_char - section_offset
            if rules.in_eeo_or_benefits_sentence(text, start, end):
                continue
            if kind not in rules.LIST_SECTIONS and rules.in_company_or_recruiting_sentence(text, start, end):
                continue
            kept.append(term)
        return kept

    def _extract_esco_terms(
        self,
        text: str,
        source_section: str,
        section_offset: int,
        requirement_type: str,
        dictionary_terms: list[ExtractedTerm],
        version: str = JOB_EXTRACTION_CONTRACT_VERSION,
    ) -> list[ExtractedTerm]:
        taken = [(term.start_char, term.end_char) for term in dictionary_terms]
        terms: list[ExtractedTerm] = []
        for start, end, label, term_type in self.esco_vocabulary.find(text):
            absolute = (section_offset + start, section_offset + end)
            if any(absolute[0] < other_end and other_start < absolute[1] for other_start, other_end in taken):
                continue
            terms.append(
                ExtractedTerm(
                    raw_text=text[start:end],
                    normalized_text=label,
                    term_type=term_type,
                    source_section=source_section,
                    evidence_sentence=self._evidence_sentence(text, start, end),
                    extraction_method=(
                        f"esco_vocabulary@{version}:"
                        f"{self.esco_vocabulary.version}:{ESCO_VOCABULARY_FILTER}"
                    ),
                    confidence_score=0.8,
                    start_char=absolute[0],
                    end_char=absolute[1],
                    requirement_type=requirement_type,
                )
            )
        return terms

    def _extract_dictionary_terms(
        self,
        text: str,
        source_section: str,
        section_offset: int,
        requirement_type: str,
        version: str = EXTRACTION_CONTRACT_VERSION,
    ) -> list[ExtractedTerm]:
        terms: list[ExtractedTerm] = []
        if self.spacy_matcher is not None and self.spacy_nlp is not None:
            return self._extract_spacy_dictionary_terms(
                text,
                source_section,
                section_offset,
                requirement_type,
                version,
            )
        for entry in self.dictionary.entries:
            for alias in sorted(entry.aliases, key=lambda value: (-len(value), value.casefold(), value)):
                pattern = re.compile(
                    rf"(?<![A-Za-z0-9+#.-]){re.escape(alias)}(?![A-Za-z0-9+#-]|\.(?=[A-Za-z0-9]))",
                    re.I,
                )
                for match in pattern.finditer(text):
                    start = section_offset + match.start()
                    end = section_offset + match.end()
                    terms.append(
                        ExtractedTerm(
                            raw_text=match.group(0),
                            normalized_text=entry.label.lower(),
                            term_type=entry.term_type,
                            source_section=source_section,
                            evidence_sentence=self._evidence_sentence(text, match.start(), match.end()),
                            extraction_method=f"dictionary@{version}",
                            confidence_score=0.9,
                            start_char=start,
                            end_char=end,
                            requirement_type=requirement_type,
                        )
                    )
        return terms

    def _extract_spacy_dictionary_terms(
        self,
        text: str,
        source_section: str,
        section_offset: int,
        requirement_type: str,
        version: str = EXTRACTION_CONTRACT_VERSION,
    ) -> list[ExtractedTerm]:
        doc = self.spacy_nlp(text)
        terms: list[ExtractedTerm] = []
        for match_id, start_token, end_token in self.spacy_matcher(doc):
            span = doc[start_token:end_token]
            label, term_type = self.spacy_nlp.vocab.strings[match_id].rsplit("::", 1)
            terms.append(
                ExtractedTerm(
                    raw_text=span.text,
                    normalized_text=label.lower(),
                    term_type=term_type,
                    source_section=source_section,
                    evidence_sentence=self._evidence_sentence(text, span.start_char, span.end_char),
                    extraction_method=f"spacy_phrase_matcher@{version}",
                    confidence_score=0.92,
                    start_char=section_offset + span.start_char,
                    end_char=section_offset + span.end_char,
                    requirement_type=requirement_type,
                )
            )
        return terms

    def _extract_regex_terms(
        self,
        text: str,
        source_section: str,
        section_offset: int,
        requirement_type: str,
        version: str = EXTRACTION_CONTRACT_VERSION,
    ) -> list[ExtractedTerm]:
        experience = {JOB_EXTRACTION_CONTRACT_VERSION: _EXPERIENCE_V3, JOB_EXTRACTION_V4: _EXPERIENCE_V4}.get(
            version, _EXPERIENCE_V2)
        patterns = [
            ("experience_indicator", experience, 0.86),
            ("qualification", _QUALIFICATION_V4 if version == JOB_EXTRACTION_V4 else _QUALIFICATION_V3, 0.82),
        ]
        if version != JOB_EXTRACTION_V4:
            # v4 extracts named certifications instead.
            patterns.append(
                ("certification", r"\b(?:certified|certification|certificate|aws certified|azure certified)\b", 0.78))
        terms: list[ExtractedTerm] = []
        for term_type, pattern_text, confidence in patterns:
            for match in re.finditer(pattern_text, text, re.I):
                terms.append(
                    ExtractedTerm(
                        raw_text=match.group(0),
                        normalized_text=(
                            " ".join(match.group(0).lower().split())
                            if version in JOB_EXTRACTION_VERSIONS
                            else match.group(0).lower()
                        ),
                        term_type=term_type,
                        source_section=source_section,
                        evidence_sentence=self._evidence_sentence(text, match.start(), match.end()),
                        extraction_method=f"regex@{version}",
                        confidence_score=confidence,
                        start_char=section_offset + match.start(),
                        end_char=section_offset + match.end(),
                        requirement_type=requirement_type,
                    )
                )
        return terms

    @staticmethod
    def _section_offset(full_text: str, section_content: str, fallback_start: int) -> int:
        if full_text[fallback_start : fallback_start + len(section_content)] == section_content:
            return fallback_start
        position = full_text.find(section_content)
        return position if position >= 0 else fallback_start

    @staticmethod
    def _requirement_type(section_type: str, document_kind: str) -> str:
        if document_kind != "job":
            return "candidate_evidence"
        if section_type in {"required_skills", "qualifications"}:
            return "required"
        if section_type == "preferred_skills":
            return "preferred"
        return "unknown"

    @staticmethod
    def _evidence_sentence(text: str, start: int, end: int) -> str:
        sentence_start = max(text.rfind(".", 0, start), text.rfind("\n", 0, start)) + 1
        sentence_end_candidates = [position for position in [text.find(".", end), text.find("\n", end)] if position != -1]
        sentence_end = min(sentence_end_candidates) if sentence_end_candidates else len(text)
        sentence = text[sentence_start:sentence_end].strip()
        relative_start = max(start - sentence_start, 0)
        relative_end = max(end - sentence_start, relative_start)
        if len(sentence) > 140 or len(re.findall(r"[•,;|]", sentence)) >= 2:
            return SkillExtractor._evidence_list_item(sentence, relative_start, relative_end)
        return sentence

    @staticmethod
    def _evidence_list_item(sentence: str, start: int, end: int) -> str:
        delimiter_matches = list(re.finditer(r"[•,;|]", sentence))
        previous_delimiters = [match.end() for match in delimiter_matches if match.end() <= start]
        next_delimiters = [match.start() for match in delimiter_matches if match.start() >= end]
        fragment_start = max(previous_delimiters) if previous_delimiters else 0
        fragment_end = min(next_delimiters) if next_delimiters else len(sentence)
        fragment = sentence[fragment_start:fragment_end].strip()
        fragment = re.sub(
            r"^(?:skills|technical skills|core skills|key skills|professional skills)\s*[:\-•]*\s*",
            "",
            fragment,
            flags=re.I,
        ).strip()
        return fragment or sentence

    @staticmethod
    def _deduplicate(terms: list[ExtractedTerm]) -> list[ExtractedTerm]:
        best_terms: dict[tuple[str, str, str], ExtractedTerm] = {}
        for term in terms:
            key = (term.normalized_text, term.term_type, term.source_section)
            existing = best_terms.get(key)
            if existing is None or term.confidence_score > existing.confidence_score:
                best_terms[key] = term
        return sorted(best_terms.values(), key=lambda item: (item.start_char, item.normalized_text))

    def _configure_spacy_matcher(self) -> None:
        try:
            import spacy
            from spacy.matcher import PhraseMatcher
        except ImportError:
            return

        self.spacy_nlp = spacy.blank("en")
        self.spacy_matcher = PhraseMatcher(self.spacy_nlp.vocab, attr="LOWER")
        for entry in self.dictionary.entries:
            patterns = [self.spacy_nlp.make_doc(alias) for alias in entry.aliases]
            self.spacy_matcher.add(f"{entry.label}::{entry.term_type}", patterns)
