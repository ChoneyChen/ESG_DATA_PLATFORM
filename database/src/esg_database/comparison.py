"""Pairwise quantitative study decisions for immutable observations."""
import re
from decimal import Decimal

from esg_data.literals import strip_text_footnotes
from esg_data.quantities import standard_unit
from esg_data.units import is_unit_expression

from .products_contracts import StudyComparison
from .projection import dated_period, period_coordinate, source_measure
from .research import quantitative_row


def issuer_relation(left, right):
    for key in ("report_company_id", "report_company"):
        a, b = getattr(left.source, key), getattr(right.source, key)
        if a and b:
            return "same" if a == b else "different"
    if left.source.pdf_sha256 and left.source.pdf_sha256 == right.source.pdf_sha256:
        return "same"
    return "unknown"


def known_coordinates(row):
    fields = {key: getattr(row.identity, key) for key in type(row.identity).model_fields if key != "dimensions"}
    fields.update(row.identity.dimensions)
    return {key: field.value for key, field in fields.items() if field.state in {"stated", "inherited"}}


def _study_coordinates(row):
    coordinates = known_coordinates(row)
    boundary = coordinates.get("reporting_boundary")
    if isinstance(boundary, str):
        # An optional serial comma in a list of bare members does not change coverage.
        # Preserve punctuation inside qualifications, names and numerical thresholds.
        boundary = " ".join(boundary.split())
        coordinates["reporting_boundary"] = re.sub(
            r"^([\w&-]+(?:, [\w&-]+)+), and ([\w&-]+)$", r"\1 and \2", boundary
        )
    return coordinates


def measurement_unit(row):
    if row.value.kind == "quantitative":
        unit = standard_unit(row.value.unit_raw)
        return unit[0] if unit else None
    return None


def _period_shape(period):
    if period.kind == "annual" and period.year:
        return "annual"
    if period.kind == "quarter" and period.year and period.quarter:
        return ("quarter", period.quarter)
    if period.start and period.end:
        return (period.kind, period.end.year-period.start.year,
                period.start.month, period.start.day, period.end.month, period.end.day)
    return None


def _shared_printed_unit(left, right):
    if left.value.kind != "quantitative" or right.value.kind != "quantitative":
        return False
    unit = left.value.unit_raw
    if not is_unit_expression(unit) or unit != right.value.unit_raw:
        return False
    if not left.source.pdf_sha256 or left.source.pdf_sha256 != right.source.pdf_sha256:
        return False
    if not left.source_row_label or left.source_row_label != right.source_row_label:
        return False
    left_rows = {(item.page_index, item.row_id) for item in left.evidence if item.role == "value"}
    return any((item.page_index, item.row_id) in left_rows for item in right.evidence if item.role == "value")


def _disclosure_measure(row):
    label = (row.source_row_label or "").strip()
    stem = strip_text_footnotes(label)
    marker = label[len(stem):] if label.startswith(stem) else ""
    # Squared and cubed notation remains meaningful even for unregistered units.
    if marker and marker not in {"²", "³"}:
        word = stem.rpartition(" ")[-1]
        # The report's stated dimension independently names the unmarked row.
        # Preserve formula subscripts, powers of units and unconfirmed numbers.
        if word == word.lower() and not is_unit_expression(word):
            if any(field.state in {"stated", "inherited"} and field.value == stem
                   for field in row.identity.dimensions.values()):
                return source_measure(row, row_label=stem)
    return source_measure(row)


def _repeat_disclosure(left, right, required_axes):
    reasons = []
    if issuer_relation(left, right) != "same" or not left.source.pdf_sha256 or not right.source.pdf_sha256:
        reasons.append("issuer_or_source_unconfirmed")
    elif left.source.pdf_sha256 == right.source.pdf_sha256:
        reasons.append("same_report")
    if not left.clause_digest or (left.clause_key, left.clause_digest) != (right.clause_key, right.clause_digest):
        reasons.append("definition_differs")
    if not dated_period(left.period) or not dated_period(right.period) or period_coordinate(left.period) != period_coordinate(right.period):
        reasons.append("same_period_unconfirmed")
    if any(row.quality != "grounded" or row.relation == "different" for row in (left, right)):
        reasons.append("disputed_source_or_target")
    unit = None
    if left.value.kind == right.value.kind == "quantitative":
        lhs, rhs = (quantitative_row(row) for row in (left, right))
        if lhs["normalization_status"] == rhs["normalization_status"] == "normalized" and lhs["unit_id"] == rhs["unit_id"]:
            unit = lhs["unit_id"]
            for field in ("value_numeric", "value_lower", "value_upper"):
                a, b = lhs.get(field), rhs.get(field)
                if (a is None) != (b is None) or (a is not None and Decimal(a) != Decimal(b)):
                    reasons.append("printed_measure_differs")
                    break
        else:
            reasons.append("normalized_unit_differs_or_unavailable")
        if not left.source_row_label or _disclosure_measure(left) != _disclosure_measure(right):
            reasons.append("printed_row_or_comparator_differs")
    else:
        reasons.append("quantitative_measurement_unavailable")
    a, b = _study_coordinates(left), _study_coordinates(right)
    for axis in sorted((a.keys() & b.keys()) - {"reporting_period"}):
        if a[axis] != b[axis]:
            reasons.append("identity_differs:" + axis)
    for axis in required_axes:
        if axis not in a or axis not in b:
            reasons.append("identity_unconfirmed:" + axis)
    return StudyComparison(left_observation_id=left.observation_id, right_observation_id=right.observation_id,
                           design="same_company_disclosure", comparable=None, duplicate_candidate=not reasons,
                           reasons=reasons, normalized_unit=unit, unit_basis="normalized" if unit else None)


def _study_definition(contract):
    # Frozen retrieval terms and annual row hints control which pages/cells were read.
    # Keep reading semantics, unit, scope, exclusions and all other frozen fields.
    body = {k: v for k, v in contract.items() if k not in {"clause_digest", "retrieval"}}
    if "reading" in body:
        reading = dict(body["reading"])
        if "vocabulary" in reading:
            reading["vocabulary"] = {k: v for k, v in reading["vocabulary"].items()
                                     if k not in {"annual_read_labels", "annual_read_exclusions"}}
        body["reading"] = reading
    return body


def compare_study(left, right, design, contract, required_axes=(), *, right_contract=None):
    """A longitudinal series fixes the subject. A cross-section fixes the period and group-level population."""
    if design == "same_company_disclosure":
        return _repeat_disclosure(left, right, required_axes)
    reasons = []
    for side, row in (("left", left), ("right", right)):
        reasons.extend(f"{side}:{reason}" for reason in row.comparison.reasons)
        if row.value.kind != "quantitative" or row.value.parse_status != "parsed":
            reasons.append(f"{side}:quantitative_measurement_unavailable")
    if left.observation_id == right.observation_id:
        reasons.append("same_observation")
    same_target = left.clause_key is not None and left.clause_key == right.clause_key
    same_digest = left.clause_digest is not None and left.clause_digest == right.clause_digest
    if not same_target or (not same_digest and not (
            contract and right_contract and _study_definition(contract) == _study_definition(right_contract))):
        reasons.append("definition_differs")
    units = [measurement_unit(row) for row in (left, right)]
    unit_basis = "normalized" if units[0] and units[0] == units[1] else None
    if design == "within_company_over_time" and units == [None, None] and _shared_printed_unit(left, right):
        unit_basis = "same_printed_row_unit"
    elif None in units:
        reasons.append("normalized_unit_unavailable")
    elif units[0] != units[1]:
        reasons.append("unit_differs")
    if left.value.kind == right.value.kind == "quantitative" and left.value.comparator != right.value.comparator:
        reasons.append("comparator_differs")
    issuer = issuer_relation(left, right)
    same_period = period_coordinate(left.period) == period_coordinate(right.period)
    a, b = _study_coordinates(left), _study_coordinates(right)
    contract = contract or {}
    axes = set(contract.get("purposes", {}).get("comparison", {}).get("required_axes", ()))
    axes.update({"reporting_entity", "reporting_boundary", "value_role", *required_axes})
    # Concrete subject, basis, and denominator can further narrow a frozen scope.
    for field in ("site", "entity_aggregation_role", "aggregation_role", "measurement_method", "denominator"):
        if field in a or field in b:
            axes.add(field)
    for scope in contract.get("output_scopes", []):
        # Different named alternatives from one clause need not share all optional coordinates.
        if not scope.get("required"):
            continue
        axes.update(name for name in scope.get("axes", {}) if name in a or name in b)
    axes.discard("reporting_period")
    if design == "cross_company":
        if issuer != "different":
            reasons.append("different_issuers_unconfirmed")
        if not same_period or not dated_period(left.period) or not dated_period(right.period):
            reasons.append("same_period_unconfirmed")
        if a.get("entity_aggregation_role") != "group" or b.get("entity_aggregation_role") != "group":
            reasons.append("group_subjects_unconfirmed")
        if not a.get("reporting_entity") or not b.get("reporting_entity"):
            reasons.append("subject_unconfirmed")
        axes.discard("reporting_entity")
    elif design == "within_company_over_time":
        if issuer != "same":
            reasons.append("same_issuer_unconfirmed")
        shape = _period_shape(left.period)
        if same_period or shape is None or shape != _period_shape(right.period):
            reasons.append("distinct_aligned_periods_unconfirmed")
    else:
        raise ValueError("Unknown study design")
    for axis in sorted(axes):
        x, y = a.get(axis), b.get(axis)
        if x is None or y is None:
            reasons.append("identity_unconfirmed:" + axis)
        elif x != y and not (axis == "value_role" and {str(x), str(y)} <= {"actual", "restated"}):
            reasons.append("identity_differs:" + axis)
    return StudyComparison(left_observation_id=left.observation_id, right_observation_id=right.observation_id,
                           design=design, comparable=not reasons, reasons=reasons, unit_basis=unit_basis, normalized_unit=units[0] if units[0] == units[1] else None)
