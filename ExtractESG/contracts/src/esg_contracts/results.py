"""Extraction delivery is an independent, validated collection of raw facts and links."""

from typing import Literal
from pydantic import Field, JsonValue, model_validator, model_serializer
from .facts import FrozenModel, SourceFact, ClauseMapping, ClauseCoverage
from .evidence import DocumentReference
from esg_data.organization import OrganizedTable


class RunError(FrozenModel):
    clause_key: str | None = None
    object_id: str | None = None
    frame_key: str | None = None
    error: str


class CandidateRejection(FrozenModel):
    clause_key: str
    object_id: str
    row_id: str | None = None
    cell_id: str | None = None
    span_id: str | None = None
    value_raw: str | None = None
    page_index: int | None = None
    candidate_kind: str | None = None
    selection: str
    reason: str


class PagePlanDecision(FrozenModel):
    page_index: int = Field(ge=0)
    rank: int | None = Field(ge=1)
    lexical_rank: int | None = Field(ge=1)
    decision: Literal["selected", "page_limit", "outside_shortlist"]
    routes: list[Literal["lexical", "fallback", "adjacent", "weak_text", "hint", "shared_table"]]
    score: float
    basis: Literal["printed_annual_row", "printed_label", "phrase", "word_group", "vocabulary", "vocabulary_value_row", "none"]
    terms: list[str]
    annual_row: bool
    exact_label: bool
    numeric_table: bool
    matched_clause_count: int


class ClausePagePlan(FrozenModel):
    clause_key: str
    contract_digest: str
    page_limit: int
    pages: list[PagePlanDecision]


class ResultAssessment(FrozenModel):
    execution_state: Literal["running", "completed", "interrupted"] = "running"
    search_coverage: Literal["in_progress", "bounded_complete", "incomplete"] = "in_progress"
    capture_result: Literal["usable", "empty"] = "empty"
    metadata_completeness: Literal["complete", "partial", "not_requested"] = "not_requested"
    comparison_status: Literal["eligible", "insufficient_context", "not_evaluated"] = "not_evaluated"
    target_facts: int = 0
    other_facts: int = 0
    unresolved_facts: int = 0
    rejected_candidates: int = 0
    periods: dict[str, int] | None = None
    clause_relationships: dict[str, int] | None = None

    @model_serializer(mode="wrap")
    def preserve_frozen_shape(self, serializer):
        body = serializer(self)
        if self.periods is None:
            body.pop("periods", None)
        if self.clause_relationships is None:
            body.pop("clause_relationships", None)
        return body


class RunSummary(FrozenModel):
    selected_clauses: int
    processed_clauses: int
    source_facts: int
    quantitative: int
    qualitative: int
    model_calls: int
    elapsed_seconds: float
    errors: list[RunError] = Field(default_factory=list)
    assessment: ResultAssessment | None = None


class FactCollection(FrozenModel):
    facts: list[SourceFact]
    clause_mappings: list[ClauseMapping]
    coverage: list[ClauseCoverage]


class OrganizationResult(FrozenModel):
    schema_version: Literal["organized-extraction-1.1"] = "organized-extraction-1.1"
    status: Literal["pending", "organized", "needs_confirmation", "partial", "failed"]
    url: str
    table_count: int | None = None
    unorganized_fact_count: int | None = None
    error: str | None = None


class FactBundle(FactCollection):
    schema_version: Literal["extraction-fact-bundle-2.2", "extraction-fact-bundle-2.3", "extraction-fact-bundle-2.4"] = "extraction-fact-bundle-2.4"
    engine_version: str
    engine_identity: dict[str, JsonValue]
    run_id: str
    document: DocumentReference
    sources: dict[str, DocumentReference] = Field(default_factory=dict)
    clause_targets: dict[str, str]
    summary: RunSummary
    organization: OrganizationResult | None = None

    @model_validator(mode="after")
    def bound_collection(self):
        ids = {fact.source_fact_id for fact in self.facts}
        if len(ids) != len(self.facts):
            raise ValueError("Repeated fact identity")
        for fact in self.facts:
            source = self.sources.get(f"{fact.ir_run_id}:{fact.ir_revision}", self.document)
            if (fact.document_id, fact.ir_run_id, fact.ir_revision) != (
                source.document_id,
                source.ir_run_id,
                source.ir_revision,
            ):
                raise ValueError("Fact belongs to a different document revision")
            if (
                fact.report_resource
                and source.report_resource
                and fact.report_resource.sha256 != source.report_resource.sha256
            ):
                raise ValueError("Fact PDF differs from its document")
        for link in self.clause_mappings:
            if link.source_fact_id not in ids:
                raise ValueError("Mapping refers to an absent fact")
            if self.clause_targets.get(link.clause_key) != link.clause_digest:
                raise ValueError("Mapping differs from frozen target")
        for coverage in self.coverage:
            if self.clause_targets.get(coverage.clause_key) != coverage.clause_digest:
                raise ValueError("Coverage differs from frozen target")
        if (
            self.summary.source_facts != len(self.facts)
            or self.summary.quantitative
            != sum(f.kind == "quantitative" for f in self.facts)
            or self.summary.qualitative
            != sum(f.kind == "assertion" for f in self.facts)
        ):
            raise ValueError("Summary differs from raw facts")
        if self.summary.selected_clauses != len(
            self.clause_targets
        ) or self.summary.processed_clauses != len(self.coverage):
            raise ValueError(
                "Summary differs from selected clauses or processed coverage"
            )
        return self


class FactPage(FactCollection):
    total: int
    returned: int
    next_cursor: str | None
    query_digest: str
    revision: int


class ClauseResultSummary(FrozenModel):
    clause_key: str
    title: str
    data_kind: Literal["quantitative", "qualitative"]
    facts: int
    relations: dict[str, int]


class ResultOverview(FrozenModel):
    run_id: str | None = None
    revision: int
    clauses: list[ClauseResultSummary]
    periods: dict[str, int]
    coverage: list[ClauseCoverage]
    summary: RunSummary | None = None


class OrganizedPage(FactPage):
    table: OrganizedTable
    periods: list[str]
    units: list[str]
    relations: dict[str, int]
