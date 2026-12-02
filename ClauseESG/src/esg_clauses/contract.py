"""The independent clause contract; no extraction engine or aggregate package dependency."""

from __future__ import annotations
from typing import Literal
from pydantic import Field, model_validator
from .base import StrictModel, digest
from .parts import (
    ReadingContract,
    RetrievalProfile,
    EvidenceRequirement,
    ClauseRelationships,
)
from .scope import OutputScope
from esg_data.organization import OrganizationSpec
from .attributes import AttributeDefinition


class ValueContract(StrictModel):
    canonical_unit: str | None = None
    unit_dimension: str | None = None
    fixed_axes: dict[str, str] = Field(default_factory=dict)


class CapturePolicy(StrictModel):
    """Raw reception owns no mandatory business identity or normalized unit."""
    missing_metadata: Literal["retain"] = "retain"
    unlisted_categories: Literal["preserve_literal"] = "preserve_literal"
    require_measurement_meaning: Literal[True] = True
    period_policy: Literal["all_reported"] = "all_reported"


class EnrichmentPolicy(StrictModel):
    identity_axes: list[str] = Field(default_factory=list)
    missing_action: Literal["annotate"] = "annotate"


class TargetPolicy(StrictModel):
    discriminating_axes: list[str] = Field(default_factory=list)
    missing_action: Literal["retain"] = "retain"
    conflict_action: Literal["separate"] = "separate"


class ComparisonPolicy(StrictModel):
    required_axes: list[str] = Field(default_factory=list)
    require_complete_scopes: bool = True


class ClausePurposes(StrictModel):
    capture: CapturePolicy = Field(default_factory=CapturePolicy)
    enrichment: EnrichmentPolicy = Field(default_factory=EnrichmentPolicy)
    target_scope: TargetPolicy = Field(default_factory=TargetPolicy)
    comparison: ComparisonPolicy = Field(default_factory=ComparisonPolicy)


class ClauseContract(StrictModel):
    schema_version: Literal["clause-contract-1.4"] = "clause-contract-1.4"
    clause_key: str = Field(min_length=1, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
    group_id: str = Field(min_length=1, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
    labels: dict[str, str]
    definition: str = Field(min_length=1)
    distinguish_from: list[str] = Field(default_factory=list)
    exclusions: list[str] = Field(min_length=1)
    data_kind: Literal["quantitative", "qualitative"]
    value: ValueContract
    attributes: dict[str, AttributeDefinition]
    output_scopes: list[OutputScope] = Field(min_length=1)
    reading: ReadingContract
    retrieval: RetrievalProfile
    evidence: list[EvidenceRequirement] = Field(min_length=1)
    organization: OrganizationSpec
    relationships: ClauseRelationships = Field(default_factory=ClauseRelationships)
    exact_labels: list[str] = Field(default_factory=list)
    provenance: dict = Field(default_factory=dict)
    readiness: Literal["ready", "blocked"] = "ready"
    blocking_reasons: list[str] = Field(default_factory=list)
    clause_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    purposes: ClausePurposes

    @model_validator(mode="after")
    def coherent(self):
        self.organization.validate_kind(self.data_kind)
        if (self.readiness == "blocked") != bool(self.blocking_reasons):
            raise ValueError("Blocked clauses require explicit unresolved requirements")
        if self.data_kind == "qualitative":
            if self.value.canonical_unit or self.reading.operator != "statement":
                raise ValueError(
                    "A qualitative clause requires statement reading and no numerical unit"
                )
        elif self.reading.operator == "statement":
            raise ValueError(
                "A quantitative clause requires a quantitative reading operator"
            )
        if len({scope.scope_id for scope in self.output_scopes}) != len(
            self.output_scopes
        ):
            raise ValueError("Repeated output scope identity")
        for name, attribute in self.attributes.items():
            for code in attribute.printed_scope_vocabulary:
                for group in attribute.printed_groups(code):
                    if not self.reading.vocabulary.get(group):
                        raise ValueError(f"Attribute {name} references an empty or unknown reading vocabulary: {group}")
        if not any(scope.required for scope in self.output_scopes):
            raise ValueError("At least one output scope must be required")
        return self

    @property
    def title(self):
        return self.labels.get("zh") or self.labels.get("en") or self.clause_key

    @property
    def dimension(self):
        return self.value.unit_dimension

    def semantic_digest(self):
        return digest(self.model_dump(mode="json", exclude={"clause_digest"}))

    def verify(self):
        if self.clause_digest != self.semantic_digest():
            raise ValueError(f"Clause content digest differs: {self.clause_key}")
        return self

    def seal(self):
        return self.model_copy(update={"clause_digest": self.semantic_digest()})

    def reading_card(self):
        """The reading port excludes presentation mechanics and resource metadata."""
        body = self.model_dump(
            mode="json",
            exclude={
                "organization",
                "purposes",
                "relationships",
                "retrieval",
                "reading",
                "attributes",
                "provenance",
                "group_id",
                "readiness",
                "blocking_reasons",
            },
        )
        body["clause_schema_version"] = body.pop("schema_version")
        body["schema_version"] = "clause-reading-card-1.1"
        body["reading"] = {
            "schema_version": self.reading.schema_version,
            "operator": self.reading.operator,
            "instructions": self.reading.instructions,
            "allow_regulatory_limit": self.reading.allow_regulatory_limit,
            "rules": [rule.model_dump(mode="json", exclude_none=True) for rule in self.reading.rules],
            "vocabulary": self.reading.vocabulary,
        }
        body["requested_identity_fields"] = [
            {"axis": axis, **self.attributes[axis].model_dump(mode="json", exclude_none=True)}
            for axis in self.attributes
        ]
        return body

    def enrichment_card(self):
        """Attribute reading needs its vocabulary, not measurement selection rules."""
        return {
            "schema_version":"clause-enrichment-card-1.0",
            "clause_key":self.clause_key,
            "definition":self.definition,
            "requested_identity_fields":[
                {"axis":axis, **attribute.model_dump(mode="json", exclude_none=True)}
                for axis,attribute in self.attributes.items()
            ],
        }

    def classification_flags(self, identity):
        flags = []
        for axis, attribute in self.attributes.items():
            field = (identity if attribute.source == "identity" else identity.get("dimensions", {})).get(axis)
            flags.extend(attribute.flags(axis, field))
        return flags
