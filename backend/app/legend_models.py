"""Schemas for drawing conventions discovered in a legend."""
from typing import Literal

from pydantic import BaseModel, Field

# Where a definition comes from. Documented bases carry the drawing package's own wording;
# inferred_pattern and generic_knowledge are provisional and must never be shown as documented.
SourceKind = Literal[
    "drawing_legend", "companion_document", "inferred_pattern", "generic_knowledge", "engineer_confirmed", "unknown",
    "project_reference",  # older name for companion_document, still accepted when reading stored data
]
DOCUMENTED = ("drawing_legend", "companion_document", "project_reference", "engineer_confirmed")
Category = Literal["instrument_symbol", "valve_symbol", "line_style", "equipment_symbol", "abbreviation", "tag_convention", "note"]
EntryStatus = Literal["suggested", "accepted", "rejected", "edited"]
ApprovalStatus = Literal["unreviewed", "approved", "rejected"]

CATEGORIES: tuple[str, ...] = (
    "instrument_symbol", "valve_symbol", "line_style", "equipment_symbol", "abbreviation", "tag_convention", "note",
)


class ConventionEntry(BaseModel):
    """One definition. The legend's own wording and its normalised reading are kept apart."""

    id: str
    category: Category
    term: str | None = None  # abbreviation, tag pattern or symbol name as written
    original_text: str  # exact legend wording
    normalized_meaning: str | None = None  # plain reading of the original, suggested by the model
    symbol_description: str | None = None  # what the symbol or line looks like, as described
    shape_hint: str | None = None  # circle | square | diamond | square+circle | ... when stated
    source_kind: SourceKind
    status: EntryStatus = "suggested"
    confidence: float | None = None
    bbox: list[float] | None = None
    original_values: dict | None = None  # values before an engineer edited the entry


class LegendRegion(BaseModel):
    id: str
    source_doc_id: str
    source_filename: str
    source_page: int  # zero-based
    bbox: list[float]
    title: str | None = None
    method: Literal["text_layer", "vision", "full_page"]
    confidence: float | None = None


class ConventionProfile(BaseModel):
    profile_id: str
    drawing_id: str  # the drawing the profile was discovered in or created for
    scope: Literal["drawing", "project", "organization"]  # project: confirmed association; organization: explicitly approved standard
    source_doc_id: str
    source_filename: str
    source_page: int
    region_bbox: list[float] | None = None
    regions: list[LegendRegion] = Field(default_factory=list)
    entries: list[ConventionEntry] = Field(default_factory=list)
    extraction_confidence: float | None = None
    approval_status: ApprovalStatus = "unreviewed"
    version: int = 1
    created_at: str
    approved_at: str | None = None
