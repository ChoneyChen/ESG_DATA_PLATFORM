"""Pipeline records: evidence/facts/goals are independent contracts."""

from __future__ import annotations
from typing import Literal, Annotated
from esg_reports.contract import ReportResource
from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator, model_serializer
from .model_providers import ModelSelection
from .data_kinds import extensible_metadata
from .data_kinds.quantitative import QuantitativeValue
from .data_kinds.qualitative import QualitativeValue


class FrozenModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class EvidenceLocation(FrozenModel):
    object_id: str = Field(min_length=1)
    object_type: Literal["cell", "text_block", "table", "report", "pdf_page"]
    page_index: int | None = Field(default=None, ge=0)
    excerpt: str = Field(min_length=1)
    role: Literal[
        "value",
        "statement",
        "row",
        "column_header",
        "unit",
        "table",
        "footnote",
        "report",
    ]
    bbox: dict[str, float | None] | None = None
    row_id: str | None = None
    column_id: str | None = None
    char_start: int | None = None
    char_end: int | None = None
    source_snapshot: str | None = None

    @model_serializer(mode="wrap")
    def source_reference_when_present(self, serializer):
        body = serializer(self)
        if self.source_snapshot is None:
            body.pop("source_snapshot", None)
        return body

    @model_validator(mode="after")
    def physical_location(self):
        if self.object_type != "report" and self.page_index is None:
            raise ValueError("Physical evidence needs its actual PDF page")
        if (self.char_start is None) != (self.char_end is None):
            raise ValueError("Character offsets must be supplied together")
        if self.char_start is not None and (
            self.char_start < 0 or self.char_end - self.char_start != len(self.excerpt)
        ):
            raise ValueError("Character offsets must bind the exact source excerpt")
        return self


class ReportedField(FrozenModel):
    state: Literal["stated", "inherited", "not_stated", "not_read", "conflict"] = (
        "not_read"
    )
    raw_text: str | None = None
    value: JsonValue = None
    evidence: list[EvidenceLocation] = Field(default_factory=list)

    @model_validator(mode="after")
    def supported_identity(self):
        if self.state in {"stated", "inherited"} and (
            not self.raw_text or self.value is None or not self.evidence
        ):
            raise ValueError(
                "A stated/inherited field needs its literal source and evidence"
            )
        if self.state in {"not_stated", "not_read"} and (
            self.raw_text is not None or self.value is not None
        ):
            raise ValueError("Unknown identity cannot carry an invented value")
        return self


class ReportedContext(FrozenModel):
    reporting_period: ReportedField = Field(default_factory=ReportedField)
    reporting_entity: ReportedField = Field(default_factory=ReportedField)
    entity_aggregation_role: ReportedField = Field(default_factory=ReportedField)
    reporting_boundary: ReportedField = Field(default_factory=ReportedField)
    measurement_method: ReportedField = Field(default_factory=ReportedField)
    value_role: ReportedField = Field(default_factory=ReportedField)
    aggregation_role: ReportedField = Field(default_factory=ReportedField)
    denominator: ReportedField = Field(default_factory=ReportedField)
    dimensions: dict[str, ReportedField] = Field(default_factory=dict)


def _wire_kind(schema):
    # Constructors may supply the Python default, but wire unions require an explicit tag.
    required=schema.setdefault("required",[])
    if "kind" not in required:required.append("kind")


class QuantitativePayload(QuantitativeValue):
    model_config=ConfigDict(json_schema_extra=_wire_kind)
    kind: Literal["quantitative"] = "quantitative"


class QualitativePayload(QualitativeValue):
    model_config=ConfigDict(json_schema_extra=_wire_kind)
    kind: Literal["assertion"] = "assertion"


class SourceFact(FrozenModel):
    schema_version: Literal["source-fact-2.0", "source-fact-2.1"] = "source-fact-2.0"
    source_fact_id: str
    source_anchor_id: str
    document_id: str
    ir_run_id: str
    ir_revision: int = Field(ge=1)
    interpretation_id: str
    report_resource: ReportResource | None = None
    value: Annotated[
        QuantitativePayload | QualitativePayload, Field(discriminator="kind")
    ]
    source_row_label: str | None = None
    identity: ReportedContext = Field(default_factory=ReportedContext)
    evidence: list[EvidenceLocation] = Field(min_length=1)
    quality: Literal["grounded", "needs_confirmation"] = "needs_confirmation"
    flags: list[str] = Field(default_factory=list)
    extensions: dict[str, JsonValue] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def extensible_annotations(cls, data):
        return extensible_metadata(cls, data)

    @model_validator(mode="after")
    def literal_evidence(self):
        if self.schema_version == "source-fact-2.1":
            if not any(item.object_type == "pdf_page" for item in self.evidence):
                raise ValueError("A page transcription needs its PDF page")
            return self
        role = "value" if self.value.kind == "quantitative" else "statement"
        raw = self.value.value_raw if role == "value" else self.value.statement_raw
        if not any(
            item.role == role and item.object_type != "report" and item.excerpt == raw
            for item in self.evidence
        ):
            raise ValueError(
                "A source fact needs physical evidence for its exact raw value"
            )
        return self

    @property
    def kind(self):
        return self.value.kind


class ScopeDifference(FrozenModel):
    axis: str = Field(min_length=1)
    reported: JsonValue
    expected: JsonValue
    raw_text: str | None = None


class ClauseMapping(FrozenModel):
    clause_key: str
    clause_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    source_fact_id: str
    match: Literal["match", "uncertain", "different"]
    reason: str
    scope_ids: list[str] = Field(default_factory=list)
    flags: list[str] = Field(default_factory=list)
    scope_differences: list[ScopeDifference] = Field(default_factory=list)

    @model_serializer(mode="wrap")
    def preserve_frozen_shape(self, serializer):
        body = serializer(self)
        if not self.scope_differences:
            body.pop("scope_differences", None)
        return body


class SearchQueryObservation(FrozenModel):
    source_snapshot: str
    level: Literal["primary", "broader"]
    returned: int = 0
    total: int | None = None
    query_digest: str | None = None


class SearchObservation(FrozenModel):
    total: int | None = Field(default=None, ge=0)
    returned: int = Field(ge=0)
    truncated: bool
    query_digest: str | None = None
    scope: dict[str, JsonValue] | None = None
    coverage_observation: str | None = None
    queries: list[SearchQueryObservation] = Field(default_factory=list)
    error: str | None = None


class PeriodCoverage(FrozenModel):
    observed_candidates: dict[str, int]
    captured_facts: dict[str, int]
    unselected_candidate_cells: list[str]
    meaning: str


class DisclosureObservation(FrozenModel):
    state: Literal["not_disclosed", "not_applicable", "not_available"]
    statement_raw: str = Field(min_length=1)
    page_index: int = Field(ge=0)
    period_raw: str | None = None
    source_row_label: str | None = None
    source_row_page_index: int | None = Field(default=None, ge=0)
    source_row_id: str | None = None
    source_column_id: str | None = None

    @model_serializer(mode="wrap")
    def printed_location_when_bound(self, serializer):
        body = serializer(self)
        for key in ("source_row_page_index", "source_row_id", "source_column_id"):
            if body.get(key) is None:
                body.pop(key, None)
        return body


class ClauseCoverage(FrozenModel):
    clause_key: str
    clause_digest: str
    state: Literal[
        "covered", "unconfirmed", "not_found", "not_covered", "failed", "cancelled"
    ]
    candidate_objects: int = 0
    inspected_objects: int = 0
    fact_count: int = 0
    required_scopes: list[str] = Field(default_factory=list)
    covered_scopes: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)
    search: SearchObservation | None = None
    periods: PeriodCoverage | None = None
    disclosure_observations: list[DisclosureObservation] = Field(default_factory=list)

    @model_serializer(mode="wrap")
    def preserve_frozen_shape(self, serializer):
        body = serializer(self)
        for key in ("search", "periods"):
            if getattr(self, key) is None:
                body.pop(key, None)
        if not self.disclosure_observations:
            body.pop("disclosure_observations", None)
        return body


class PipelineBudget(FrozenModel):
    max_model_calls: int = Field(default=128, ge=1, le=2000)
    max_objects_per_clause: int = Field(default=100, ge=1, le=1000)
    max_output_tokens: int = Field(default=4096, ge=128, le=8192)
    timeout_seconds: float = Field(default=14400, ge=1, le=86400)


class RunRequest(FrozenModel):
    ir_run_id: str | None = Field(default=None, min_length=1)
    asset_id: str | None = Field(default=None, min_length=1)
    clause_keys: list[str] = Field(default_factory=list)
    selection: str | None = None
    name: str = Field(default="报告提取", min_length=1, max_length=120)
    budget: PipelineBudget = Field(default_factory=PipelineBudget)
    model_selection: ModelSelection | None = None
    document_model_selection: ModelSelection | None = None

    @model_serializer(mode="wrap")
    def preserve_legacy_shape(self, serializer):
        body = serializer(self)
        for key in ("ir_run_id", "asset_id", "model_selection", "document_model_selection"):
            if getattr(self, key) is None:
                body.pop(key, None)
        return body

    @model_validator(mode="after")
    def one_selection(self):
        if bool(self.clause_keys) == bool(self.selection):
            raise ValueError("Provide clause identities or one named selection")
        if bool(self.asset_id) == bool(self.ir_run_id):
            raise ValueError("Provide one PDF asset or one existing IR identity")
        if self.document_model_selection and self.document_model_selection.model == "deepseek-v4-pro":
            raise ValueError("Document image reading requires a vision model")
        return self
