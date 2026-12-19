"""Role-local choices of exact saved text; citation selection implies no grade.

Offsets are Python string positions (Unicode code points), not encoded bytes
or grapheme clusters. Full originals and context remain in the owning packets;
this catalogue adds bounded contiguous quotation choices without rewriting them.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Literal

from pipeline.evaluation.models import CaseRecord, ViewSnapshot, record_digest
from pipeline.evaluation.rubric import Warrant, eligible_sources, visible_fields

CitationRole = Literal["source_intent", "newcomer", "source_assessor"]


@dataclass(frozen=True)
class ChunkPolicy:
    version: str = "unicode_windows.v1"
    window_chars: int = 768
    stride_chars: int = 384
    offset_unit: str = "unicode_code_points"

    def __post_init__(self) -> None:
        if (not self.version.strip() or self.offset_unit != "unicode_code_points"
                or type(self.window_chars) is not int or type(self.stride_chars) is not int
                or not 0 < self.stride_chars <= self.window_chars):
            raise ValueError("Invalid citation chunk policy")


DEFAULT_CHUNK_POLICY = ChunkPolicy()


@dataclass(frozen=True)
class CitationEntry:
    citation_id: str
    kind: Literal["source", "visible"]
    ref_id: str
    quote: str
    start: int
    end: int

    def __post_init__(self) -> None:
        if (not self.citation_id.strip() or not self.ref_id.strip() or not self.quote.strip()
                or self.kind not in {"source", "visible"}
                or type(self.start) is not int or type(self.end) is not int
                or self.start < 0 or self.end <= self.start or len(self.quote) != self.end - self.start):
            raise ValueError("Citation entry requires a nonblank contiguous text window")


@dataclass(frozen=True)
class _CitationText:
    namespace: Literal["S", "V", "M"]
    kind: Literal["source", "visible"]
    ref_id: str
    text: str


def _citation_id(text: _CitationText, quote: str, start: int, end: int) -> str:
    # Reference identity is included even when two records have identical text.
    return text.namespace + record_digest({
        "kind": text.kind, "ref_id": text.ref_id, "quote": quote, "start": start, "end": end,
    })[:12]


def _entries(text: _CitationText, policy: ChunkPolicy) -> tuple[CitationEntry, ...]:
    entries = []
    start = 0
    while start < len(text.text):
        end = min(start + policy.window_chars, len(text.text))
        quote = text.text[start:end]
        if quote.strip():
            entries.append(CitationEntry(_citation_id(text, quote, start, end), text.kind,
                                         text.ref_id, quote, start, end))
        if end == len(text.text):
            break
        start += policy.stride_chars
    return tuple(entries)


@dataclass(frozen=True)
class CitationCatalog:
    role: CitationRole
    chunk_policy: ChunkPolicy
    entries: tuple[CitationEntry, ...]
    _texts: tuple[_CitationText, ...] = field(repr=False)

    def __post_init__(self) -> None:
        if self.role not in {"source_intent", "newcomer", "source_assessor"}:
            raise ValueError("Citation catalog requires an admitted role")
        if not isinstance(self.entries, tuple) or not isinstance(self._texts, tuple):
            raise ValueError("Citation catalog inputs must be immutable tuples")
        texts = {(text.kind, text.ref_id): text for text in self._texts}
        if len(texts) != len(self._texts) or len({entry.citation_id for entry in self.entries}) != len(self.entries):
            raise ValueError("Duplicate citation text identity or citation ID")
        for text in self._texts:
            if ((self.role == "newcomer" and text.kind != "visible")
                    or (self.role == "source_intent" and text.kind != "source")):
                raise ValueError("Citation text is outside its role")
            namespace = "S" if text.kind == "source" else "M" if text.ref_id == "/markdown" else "V"
            if text.namespace != namespace:
                raise ValueError("Citation namespace disagrees with canonical text identity")
        for entry in self.entries:
            authorized_text = texts.get((entry.kind, entry.ref_id))
            if (authorized_text is None or entry.end > len(authorized_text.text)
                    or entry.quote != authorized_text.text[entry.start:entry.end]
                    or entry.citation_id != _citation_id(authorized_text, entry.quote, entry.start, entry.end)):
                raise ValueError("Citation is not an exact authorized text slice")

    @property
    def digest(self) -> str:
        # Deliberately excludes private case identity, provenance and view hashes.
        return record_digest({"role": self.role, "chunk_policy": asdict(self.chunk_policy),
                              "entries": [asdict(entry) for entry in self.entries]})

    def packet(self) -> dict:
        """Return fresh JSON-safe choices; never expose the private text map."""
        return {"schema_version": "citation_catalog.v1", "role": self.role,
                "chunk_policy": asdict(self.chunk_policy), "catalog_sha256": self.digest,
                "entries": [asdict(entry) for entry in self.entries]}

    def resolve(self, citation_id: str) -> Warrant:
        """Resolve this work's choices only; never search or repair another ID."""
        if isinstance(citation_id, str):
            for entry in self.entries:
                if entry.citation_id == citation_id:
                    return Warrant(kind=entry.kind, ref_id=entry.ref_id, quote=entry.quote)
        raise ValueError("Citation ID is not offered in this role-local catalog")


def build_citation_catalog(role: CitationRole, case: CaseRecord, view: ViewSnapshot | None = None,
                           *, chunk_policy: ChunkPolicy = DEFAULT_CHUNK_POLICY) -> CitationCatalog:
    """Offer all eligible originals and/or only the exact selected visible view."""
    if role not in {"source_intent", "newcomer", "source_assessor"}:
        raise ValueError("Citation catalogs do not support this role")
    # Revalidate host records to catch nested mutation/model_copy hash changes.
    case = CaseRecord.model_validate(case.model_dump())
    texts: list[_CitationText] = []
    if role != "newcomer":
        texts.extend(_CitationText("S", "source", ref_id, text)
                     for ref_id, text in sorted(eligible_sources(case).items()))
    if role != "source_intent":
        if view is None or view not in case.views or case.completion.manuscript != "present":
            raise ValueError("Citation catalog requires the exact selected case view")
        fields = visible_fields(view)
        texts.extend(_CitationText("V", "visible", ref_id, text) for ref_id, text in sorted(fields.items()))
        texts.append(_CitationText("M", "visible", "/markdown", view.markdown))
    immutable_texts = tuple(texts)
    return CitationCatalog(role, chunk_policy,
                           tuple(entry for text in immutable_texts for entry in _entries(text, chunk_policy)),
                           immutable_texts)
