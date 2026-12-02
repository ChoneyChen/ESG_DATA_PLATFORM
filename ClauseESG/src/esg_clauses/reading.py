"""Generic interpreter for clause-owned reading rules and vocabulary."""

from __future__ import annotations

import re

from dataclasses import dataclass

from esg_data.normalize import fold
from esg_data.literals import strip_text_footnotes
from esg_data.quantities import standard_unit
from esg_data.units import unit_dimension


@dataclass
class GuardResult:
    ok: bool
    status: str | None = None  # None keeps the bind status; "review" demotes
    flags: tuple[str, ...] = ()


def _reject(flag: str) -> GuardResult:
    return GuardResult(False, "rejected", (flag,))


MARKUP_RE = re.compile(r"[$\\{}^]|_(?=[{\w])|\\(?:mathrm|text|operatorname)")
THIRD_SCOPE_CONTINUATION = re.compile(
    r"\s*(?:,?\s*(?:and|plus)\b|[,/+&、及和与])\s*(?:scope\s*|范围\s*|范畴\s*)?[3三](?!\d)", re.I,
)


def normalize(text: str | None) -> str:
    """Folded text with OCR math markup removed: `$ SO_{{2}} $` -> `so2`.

    Ambiguous OCR symbols are not repaired into a different pollutant.
    """
    folded = fold(strip_text_footnotes(text))
    folded = re.sub(
        r"\$\s*([^$]{1,40}?)\s*\$",
        lambda m: MARKUP_RE.sub("", m.group(1)).replace(" ", ""),
        folded,
    )
    parts = [part.strip() for part in MARKUP_RE.sub("", folded).split(" › ")]
    return " › ".join(parts)


def _match(terms, text: str | None) -> bool:
    """A declared term matches by its own rule: substring or ``re:`` pattern."""
    folded = fold(text or "")
    for term in terms or ():
        if not term:
            continue
        if term.startswith("re:"):
            if re.search(term[3:], folded, re.I):
                return True
        elif term.casefold() in folded:
            return True
    return False


def _vocab(reading, name: str) -> list[str]:
    return list((getattr(reading, "vocabulary", {}) or {}).get(name, []))


def reported_combined_ghg_scope(clause, label: str | None) -> str | None:
    """Read the explicitly combined Scope 1 and 2 label using the clause vocabulary."""
    if not label or "ghg_scope" not in clause.purposes.target_scope.discriminating_axes:
        return None
    text = fold(label)
    if _match(_vocab(clause.reading, "scope3"), label):
        return None
    for term in _vocab(clause.reading, "combined_scope"):
        pattern = term[3:] if term.startswith("re:") else re.escape(fold(term))
        match = re.search(rf"(?:{pattern})(?!\d)", text, re.I)
        if match and not THIRD_SCOPE_CONTINUATION.match(text[match.end():]):
            return "scope_1_2"
    return None


def reported_scope3_category(clause, label: str | None, unit: str | None) -> str | None:
    """Recognize a whole-scope row from the clause's exact printed labels."""
    terms = _vocab(clause.reading, "scope3_total_label")
    if not label or not terms:
        return None
    name = normalize(label).replace("（", "(").replace("）", ")")
    if unit:
        name = name.removesuffix(f"({normalize(unit)})").rstrip()
    return "total" if _match(terms, name) else None


def reported_ghg_axes(clause, label, attributes):
    """Use the printed scope and method independently for a method-specific target."""
    reading = clause.reading
    if not label or not _vocab(reading, "aggregate_ghg_label"):
        return {}
    combined = reported_combined_ghg_scope(clause, label)
    scope_terms = {
        "scope_1": _vocab(reading, "scope1"),
        "scope_2": _vocab(reading, "confirmed_scope2_terms"),
        "scope_3": _vocab(reading, "scope3"),
    }
    explicit_label = normalize(label)
    attribute_raw = attributes.get("ghg_scope") or ""
    axes = {}
    # A specific label is more reliable than inferred attributes. An explicitly
    # organization-wide total is not Scope 2 merely because a method is named.
    label_codes = [code for code, terms in scope_terms.items() if _match(terms, explicit_label)]
    if combined:
        axes["ghg_scope"] = (label, combined)
    elif len(label_codes) == 1:
        axes["ghg_scope"] = (label, label_codes[0])
    elif label_codes or _match(_vocab(reading, "aggregate_ghg_label"), explicit_label):
        axes["ghg_scope"] = (label, "total")
    elif len(codes := [code for code, terms in scope_terms.items() if _match(terms, attribute_raw)]) == 1:
        axes["ghg_scope"] = (attribute_raw, codes[0])
    method_terms = {code: _vocab(reading, terms) for code, terms in (
        ("market_based", "market_method"), ("location_based", "location_method"),
    )}
    for raw in (explicit_label, attributes.get("measurement_method")):
        if raw and len(codes := [code for code, terms in method_terms.items() if _match(terms, raw)]) == 1:
            axes["measurement_method"] = (label if raw == explicit_label else raw, codes[0])
            break
    return axes


def _row_topic_wording(label, unit):
    """Accept a publisher moving the same unit into the row heading."""
    if not isinstance(label, str):
        return ""
    suffix = re.search(r"\s*[(（]([^()（）]+)[)）]\s*$", label)
    if suffix and (measure := standard_unit(unit)) and standard_unit(suffix[1]) == measure:
        return label[:suffix.start()].strip()
    return label


def printed_scope_axes(clause, label, attributes, unit=None):
    """Resolve a declared measurement or boundary using that row's printed words."""
    reported, unconfirmed = {}, []
    for axis, attribute in clause.attributes.items():
        terms = attribute.printed_scope_vocabulary
        if not terms:
            continue
        verified = None
        supplied = attributes.get(axis)
        row_topic = axis == "source_row_topic"
        if row_topic and unit_dimension(unit) != clause.value.unit_dimension:
            continue
        wordings = (label,) if row_topic else (label, supplied)
        for words in wordings:
            if not isinstance(words, str) or not words.strip():
                continue
            wording = _row_topic_wording(words, unit) if row_topic else words
            codes = [code for code in terms if any(
                _match(_vocab(clause.reading, name), wording) for name in attribute.printed_groups(code))]
            if codes:
                if len(codes) == 1:
                    code = codes[0]
                    # A narrower printed series (e.g. a product or business unit) survives.
                    if not row_topic or not supplied or any(
                        _match(_vocab(clause.reading, name), _row_topic_wording(supplied, unit))
                        for name in attribute.printed_groups(code)
                    ):
                        verified = (words, code)
                break
        if verified:
            reported[axis] = verified
        # A vocabulary that only names alternatives can identify a conflict.
        # Only require confirmation when it also defines how to identify the target.
        elif clause.value.fixed_axes.get(axis) in terms:
            unconfirmed.append(axis)
    # A GHG rule may name complete printed labels sufficient to fill an omitted scope.
    # Other row labels and attributes keep their existing interpretation.
    supplied = attributes.get("ghg_scope")
    if label and "ghg_scope" in clause.attributes and not (isinstance(supplied, str) and supplied.strip()):
        for rule in clause.reading.rules:
            scope = rule.params.get("scope")
            if rule.rule == "ghg_scope" and scope in {"scope_1", "scope_2", "scope_3"} and _match(rule.terms, label):
                reported.setdefault("ghg_scope", (label, scope))
                break
    return reported, unconfirmed


def reported_label_conflict(clause, label, *, unit_dimension):
    """Recognize only contradictions declared by a clause, keeping the disclosure."""
    if not label:
        return None
    vocabulary = clause.reading.vocabulary
    if unit_dimension == "volume" and _match(vocabulary.get("carrier_volume_terms"), normalize(label)):
        return "The printed row is total exhaust volume, rather than a pollutant quantity"
    if (_match(vocabulary.get("non_target_measure_terms"), normalize(label)) and
            not _match(vocabulary.get("target_measure_terms"), normalize(label))):
        return "The printed row names a different measurement from the target"
    return None


def matches_reported_statement(clause, statement: str) -> bool:
    """Recognize an affirmative disclosure using the clause's declared terms."""
    if clause.data_kind != "qualitative" or not _match(
        _vocab(clause.reading, "matching_statement_terms"), statement,
    ):
        return False
    result = check_reading(clause, statement, None, None, None)
    return result.ok and result.status is None


def _rule_scope(
    rule, *, text: str, subject: str, scope_text: str, evidence_text: str, unit: str
) -> str:
    return {
        "text": text,
        "subject": subject,
        "scope_text": scope_text,
        "evidence": evidence_text,
        "unit": unit or "",
        "all": " ".join(
            part for part in (scope_text, evidence_text, unit or "") if part
        ),
    }.get(rule.scope, text)


def _unit_rule(
    rule, *, dimension: str | None, scope_text: str, text: str, metric, flags: list[str]
) -> GuardResult | None:
    allowed = set(rule.allowed)
    params = rule.params or {}
    if dimension is None:
        if params.get("allow_missing", True):
            return None
        return _reject("unit_missing")
    if dimension in allowed:
        if params.get("ratio_review") and dimension == "ratio":
            flags.append(str(params["ratio_review"]))
        return None
    intensity_metric = bool(
        metric
        and (
            (metric.dimension or "").endswith("intensity")
            or metric.dimension == "ratio"
        )
    )
    if dimension.endswith("intensity") and not intensity_metric:
        return _reject("unit_is_intensity")
    if (
        params.get("mass_label_review")
        and dimension == "mass"
        and _match(_vocab(metric.reading, "ghg_label"), scope_text)
    ):
        flags.append("co2e_implied_by_label_mass_unit")
        return None
    return _reject(f"unit_dimension_{dimension}_not_{'_or_'.join(sorted(allowed))}")


def _ghg_scope(
    rule,
    *,
    reading,
    text: str,
    subject: str,
    scope_text: str,
    evidence_text: str,
    dimension: str | None,
    unit: str | None,
    flags: list[str],
) -> GuardResult | None:
    params = rule.params or {}
    scope = params.get("scope", "any")
    combined = _match(
        _vocab(reading, "combined_scope"), subject if subject != text else scope_text
    )
    ambiguous = False
    if scope in {"scope_1", "scope_2", "scope_3"} and not combined:
        # Overlapping aliases describe one phrase. An adjacent parenthesis
        # qualifies that phrase: "Indirect emissions (Scope 3)" is one scope.
        names = ("scope1", "scope2", "scope3")
        mentions = []
        for name in names:
            for term in _vocab(reading, name):
                pattern = term[3:] if term.startswith("re:") else re.escape(fold(term))
                for match in re.finditer(pattern, subject, re.I):
                    start, end = match.span()
                    # A vocabulary alias may end at singular "emission" while
                    # the source uses "emissions"; keep its whole word.
                    end += len(re.match(r"[a-z]*", subject[end:], re.I).group())
                    suffix = re.match(r"\s*[（(]([^()（）]+)[)）]", subject[end:])
                    prefix = re.search(r"[（(]([^()（）]+)[)）]\s*$", subject[:start])
                    qualifier = suffix or prefix
                    qualified = {
                        other for other in names
                        if qualifier and _match(_vocab(reading, other), qualifier[1])
                    }
                    qualified_name = name
                    if len(qualified) == 1:
                        qualified_name = qualified.pop()
                        if suffix:
                            end += suffix.end()
                    mentions.append((start, -end, qualified_name))
        mentions.sort()
        scopes = set()
        previous_end = -1
        for start, negative_end, name in mentions:
            if start >= previous_end:
                scopes.add(name)
                previous_end = -negative_end
        ambiguous = len(scopes) > 1
        if ambiguous:
            flags.append("ghg_scope_ambiguous")
        elif scopes and {"scope_1":"scope1", "scope_2":"scope2", "scope_3":"scope3"}[scope] not in scopes:
            return _reject("label_not_scope3" if scope == "scope_3" else "label_not_this_scope")
    if scope == "scope_1":
        if not _match(_vocab(reading, "scope1"), subject):
            return _reject("label_not_this_scope")
        if combined:
            return _reject("label_is_combined_scopes")
    elif scope == "scope_2":
        if not _match(_vocab(reading, "scope2"), subject):
            return _reject("label_not_this_scope")
        if combined:
            return _reject("label_is_combined_scopes")
        if not ambiguous and _match(_vocab(reading, "scope3"), text):
            return _reject("label_is_scope3")
    elif scope == "scope_3":
        target = subject if subject != text else scope_text
        if not _match(_vocab(reading, "scope3"), target):
            return _reject("label_not_scope3")
        if combined:
            return _reject("label_is_combined_scopes")
    else:
        if params.get("single_scope_forbidden"):
            has = {
                name
                for name in ("scope1", "scope2", "scope3")
                if _match(_vocab(reading, name), scope_text)
            }
            if has and len(has) < 3:
                return _reject("label_single_scope_intensity_not_total")
    if params.get("method_check"):
        method_text = f"{scope_text} {evidence_text}"
        market = _match(_vocab(reading, "market_method"), method_text)
        location = _match(_vocab(reading, "location_method"), method_text)
        wanted = params.get("method")
        if wanted == "location_based":
            if market and not location:
                return _reject("method_not_location_based")
            if market and location:
                flags.append("scope2_method_ambiguous")
        elif wanted == "market_based":
            if location and not market:
                return _reject("method_not_market_based")
            if market and location:
                flags.append("scope2_method_ambiguous")
    return None


def _ghg_composition(
    rule, *, reading, text: str, scope_text: str, evidence_text: str, flags: list[str]
) -> GuardResult | None:
    if not _match(_vocab(reading, "ghg_label"), text):
        return _reject("label_not_ghg_emissions")
    has_scope_words = any(
        _match(_vocab(reading, name), text) for name in ("scope1", "scope2", "scope3")
    )
    evidence = text if has_scope_words else f"{text} {evidence_text}"
    has_12 = bool(
        (
            _match(_vocab(reading, "scope1"), evidence)
            and _match(_vocab(reading, "scope2"), evidence)
        )
        or _match(_vocab(reading, "combined_scope"), evidence)
    )
    has_3 = _match(_vocab(reading, "scope3"), evidence)
    total = _match(_vocab(reading, "total"), text)
    if has_12 and not has_3:
        return _reject("label_missing_scope3_for_total")
    if (
        has_3
        and not has_12
        and (
            total
            or _match(_vocab(reading, "scope1"), evidence)
            or _match(_vocab(reading, "scope2"), evidence)
        )
    ):
        return _reject("label_scope3_total_not_all_scopes")
    if (
        (
            _match(_vocab(reading, "scope1"), evidence)
            or _match(_vocab(reading, "scope2"), evidence)
        )
        and not has_12
        and not has_3
    ):
        return _reject("label_single_scope_not_all_scopes")
    method_text = f"{scope_text} {evidence_text}"
    market = _match(_vocab(reading, "market_method"), method_text)
    location = _match(_vocab(reading, "location_method"), method_text)
    if market and not location:
        return _reject("method_not_location_based")
    if market and location:
        flags.append("scope2_method_ambiguous")
    if _match(_vocab(reading, "consolidation_boundary"), text):
        flags.append("consolidation_boundary_differs")
    return None


def _pollutant_medium(rule, *, reading, text: str, subject: str) -> GuardResult | None:
    medium = (rule.params or {}).get("medium", "air")
    allowed_name, other_name = (
        ("air_pollutant", "water_pollutant")
        if medium == "air"
        else ("water_pollutant", "air_pollutant")
    )
    own_only, other_only = (
        ("air_only", "water_only") if medium == "air" else ("water_only", "air_only")
    )
    if not _match(_vocab(reading, allowed_name), subject):
        return _reject("label_not_a_pollutant_for_medium")
    if _match(_vocab(reading, other_only), text) and not _match(
        _vocab(reading, own_only), text
    ):
        return _reject("pollutant_belongs_to_other_medium")
    return None


def _water_concept(
    rule,
    *,
    reading,
    text: str,
    subject: str,
    scope_text: str,
    component: bool,
    total: bool,
    flags: list[str],
) -> GuardResult | None:
    concept = (rule.params or {}).get("concept", "consumption")
    if (
        _match(_vocab(reading, "intensity"), text)
        or _match(_vocab(reading, "ratio_word"), text)
        or _match(_vocab(reading, "change"), text)
    ):
        return _reject("label_is_ratio_intensity_or_change")
    if _match(_vocab(reading, "not_water"), text) and not _match(
        _vocab(reading, "water_word"), text
    ):
        return _reject("label_not_about_water")
    consumption = _match(_vocab(reading, "water_consumption"), scope_text)
    withdrawal = _match(_vocab(reading, "withdrawal"), text)
    discharge = _match(_vocab(reading, "discharge"), text)
    recycle = _match(_vocab(reading, "recycle"), text)
    risk = _match(_vocab(reading, "risk_area"), text)
    if concept == "consumption":
        if not _match(_vocab(reading, "water_consumption"), subject):
            return _reject("label_not_water_consumption")
        if withdrawal and not consumption:
            return _reject("label_is_withdrawal")
        if risk:
            return _reject("label_is_risk_area_subset")
        if discharge or recycle:
            return _reject("label_is_discharge_or_recycling")
    elif concept == "risk_area":
        if not (consumption and risk):
            return _reject("label_not_water_consumption_in_risk_areas")
        if withdrawal:
            return _reject("label_is_withdrawal_in_risk_areas")
    elif concept == "recycled":
        if not _match(_vocab(reading, "recycle"), subject):
            return _reject("label_not_recycled_or_reused_water")
        if _match(_vocab(reading, "waste_solid"), scope_text) and not _match(
            _vocab(reading, "recycled_water"), text
        ):
            return _reject("label_is_solid_waste_not_water")
        if _match(_vocab(reading, "alternative_source"), text) and _match(
            _vocab(reading, "consumption_terms"), text
        ):
            flags.append("reclaimed_water_as_alternative_source")
    elif concept == "withdrawal":
        if not _match(_vocab(reading, "withdrawal"), subject):
            return _reject("label_not_water_withdrawal")
        if discharge or recycle or risk or consumption:
            return _reject("label_is_other_water_concept")
        if _match(_vocab(reading, "water_use_only"), text) and not _match(
            _vocab(reading, "withdrawal"), text
        ):
            flags.append("water_use_reported_as_withdrawal")
    elif concept == "discharge":
        if not _match(_vocab(reading, "discharge"), scope_text):
            return _reject("label_not_water_discharge")
        if risk or recycle:
            return _reject("label_is_other_water_concept")
    if concept in {"consumption", "withdrawal", "discharge", "recycled"}:
        qualifier = (
            _match(_vocab(reading, "freshwater"), text)
            or _match(_vocab(reading, "non_fresh"), text)
            or _match(_vocab(reading, "water_source"), text)
            or (concept == "discharge" and _match(_vocab(reading, "water_dest"), text))
        )
        if component and not total:
            return _reject("component_row")
        if qualifier:
            if total or consumption:
                return None
            return _reject("component_by_source_or_destination")
    return None


def _waste_concept(
    rule, *, reading, text: str, subject: str, scope_text: str, flags: list[str]
) -> GuardResult | None:
    hazardous = (rule.params or {}).get("hazardous")
    total = _match(_vocab(reading, "total"), text)
    if hazardous is True:
        if not (
            _match(_vocab(reading, "waste"), subject)
            and _match(_vocab(reading, "hazardous"), text)
        ):
            return _reject("label_not_hazardous_waste")
        if _match(_vocab(reading, "non_hazardous"), text) and not _match(
            _vocab(reading, "hazardous"), text
        ):
            return _reject("label_is_non_hazardous_waste")
        if _match(_vocab(reading, "waste_dest"), text) and not _match(
            _vocab(reading, "generated"), text
        ):
            return _reject("label_is_treatment_route_not_generated")
        return None
    if not _match(_vocab(reading, "waste"), subject):
        return _reject("label_not_waste")
    if _match(_vocab(reading, "waste_category"), text):
        return _reject("label_is_waste_category")
    if _match(_vocab(reading, "waste_solid"), text) and not total:
        return _reject("label_is_waste_category")
    if _match(_vocab(reading, "ratio_word"), text) or _match(
        _vocab(reading, "intensity"), text
    ):
        return _reject("label_is_ratio_or_intensity")
    if _match(_vocab(reading, "hazardous"), text) and not total:
        return _reject("label_is_hazardous_subset")
    if _match(_vocab(reading, "waste_dest"), text) and not _match(
        _vocab(reading, "generated"), text
    ):
        return _reject("label_is_treatment_route_not_generated")
    return None


def check_reading(
    metric,
    label: str,
    section: str | None,
    unit: str | None,
    dimension: str | None,
    *,
    evidence: str | None = None,
    requirements_only: bool = False,
) -> GuardResult:
    """Evaluate clause rules; candidate selection uses positive requirements only."""
    reading = getattr(metric, "reading", None)
    text = normalize(label)
    section = normalize(section)
    unit = normalize(unit) if unit else unit
    scope_text = f"{section or ''} {text}"
    evidence_text = normalize(evidence) if evidence else ""
    if reading is None:
        return GuardResult(True, None, ())
    flags: list[str] = []
    review = False
    last = text.split(" › ")[-1]
    subject = scope_text if _match(_vocab(reading, "subject_generic"), last) else text
    component = _match(_vocab(reading, "component_prefix"), last)
    other_item = _match(_vocab(reading, "other_member"), last)
    intensity_metric = bool(
        metric
        and (
            (metric.dimension or "").endswith("intensity")
            or metric.dimension == "ratio"
        )
    )
    if unit and (dimension or "").endswith("intensity") and not intensity_metric:
        return _reject("unit_is_intensity")
    for rule in getattr(reading, "rules", ()):
        if requirements_only and rule.rule not in {"require_any", "require_all"}:
            continue
        target = _rule_scope(
            rule,
            text=text,
            subject=subject,
            scope_text=scope_text,
            evidence_text=evidence_text,
            unit=unit or "",
        )
        if rule.rule == "require_any":
            if not _match(rule.terms, target):
                return _reject(rule.reason or "concept")
        elif rule.rule == "require_all":
            if not all(_match([term], target) for term in rule.terms):
                return _reject(rule.reason or "concept")
        elif rule.rule in {"forbid_any", "forbid_any_unless"}:
            if _match(rule.terms, target) and not (
                rule.unless_terms and _match(rule.unless_terms, target)
            ):
                return _reject(rule.reason or "concept")
        elif rule.rule == "forbid_if_all":
            if _match(rule.if_terms, target) and _match(rule.terms, target):
                return _reject(rule.reason or "concept")
        elif rule.rule == "reject_component":
            hit = _match(rule.terms, text) if rule.terms else (component or other_item)
            if hit and not (rule.unless_terms and _match(rule.unless_terms, target)):
                return _reject(rule.reason or "component_row")
        elif rule.rule == "flag_review":
            if _match(rule.terms, target) and not (
                rule.unless_terms and _match(rule.unless_terms, target)
            ):
                flags.append(rule.flag or "review")
                review = True
        elif rule.rule == "unit_dimension":
            rejected = _unit_rule(
                rule,
                dimension=dimension,
                scope_text=scope_text,
                text=text,
                metric=metric,
                flags=flags,
            )
            if rejected is not None:
                return rejected
        elif rule.rule == "ratio_required":
            if dimension != "ratio" and not (
                _match(_vocab(reading, "ratio_word"), scope_text)
                or _match(_vocab(reading, "ratio_word"), unit or "")
            ):
                return _reject(rule.reason or "not_a_ratio")
        elif rule.rule == "ghg_unit":
            if (
                unit
                and dimension != "ghg-emissions"
                and not _match(_vocab(reading, "ghg_unit"), unit)
            ):
                if dimension == "mass" and _match(
                    _vocab(reading, "ghg_label"), scope_text
                ):
                    flags.append("co2e_implied_by_label_mass_unit")
                    review = True
                else:
                    return _reject("unit_not_co2e")
        elif rule.rule == "ghg_scope":
            rejected = _ghg_scope(
                rule,
                reading=reading,
                text=text,
                subject=subject,
                scope_text=scope_text,
                evidence_text=evidence_text,
                dimension=dimension,
                unit=unit,
                flags=flags,
            )
            if rejected is not None:
                return rejected
        elif rule.rule == "ghg_scope_composition":
            rejected = _ghg_composition(
                rule,
                reading=reading,
                text=text,
                scope_text=scope_text,
                evidence_text=evidence_text,
                flags=flags,
            )
            if rejected is not None:
                return rejected
        elif rule.rule == "pollutant_medium":
            rejected = _pollutant_medium(
                rule, reading=reading, text=text, subject=subject
            )
            if rejected is not None:
                return rejected
        elif rule.rule == "water_concept":
            rejected = _water_concept(
                rule,
                reading=reading,
                text=text,
                subject=subject,
                scope_text=scope_text,
                component=component,
                total=_match(_vocab(reading, "total"), text),
                flags=flags,
            )
            if rejected is not None:
                return rejected
        elif rule.rule == "waste_concept":
            rejected = _waste_concept(
                rule,
                reading=reading,
                text=text,
                subject=subject,
                scope_text=scope_text,
                flags=flags,
            )
            if rejected is not None:
                return rejected
    if any(flag == "scope2_method_ambiguous" for flag in flags):
        review = True
    if any(
        flag in {"consolidation_boundary_differs", "co2e_implied_by_label_mass_unit"}
        for flag in flags
    ):
        review = True
    return GuardResult(
        True, "review" if review or flags else None, tuple(dict.fromkeys(flags))
    )
