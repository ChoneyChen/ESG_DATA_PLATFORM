"""Score frozen extraction results against independently reviewed PDF cells. No model or service calls."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import unicodedata


def normalized(value):
    return " ".join(unicodedata.normalize("NFC", str(value)).casefold().split()) if value is not None else None


def supports(actual, accepted):
    choices = accepted if isinstance(accepted, list) else [accepted]
    return any(normalized(value) in {normalized(choice) for choice in choices} for value in actual)


def actual_fields(fact):
    identity = fact["identity"]
    fields = {**identity, **identity.get("dimensions", {})}
    result = {}
    for key, field in fields.items():
        if key != "dimensions" and field and field.get("state") in {"stated", "inherited"}:
            result[key] = [value for value in (field.get("raw_text"), field.get("value")) if value is not None]
    result["row"] = [fact.get("source_row_label")]
    return result


def score(reference, bundle, traces):
    if not reference.get("source_sha256") or reference["source_sha256"] != bundle["document"].get("source_sha256"):
        raise ValueError("The reference and result must identify the same PDF bytes")
    scopes = {(row["clause"], row["page"]) for row in reference["reviewed_pages"]}
    expected = reference["facts"]
    if any((row["clause"], row["page"]) not in scopes for row in expected):
        raise ValueError("A reference fact falls outside the reviewed pages")
    selected = {key for key, _ in scopes}
    by_id = {fact["source_fact_id"]: fact for fact in bundle["facts"]}
    predictions = []
    outside = []
    for mapping in bundle["clause_mappings"]:
        if mapping["match"] != "match" or mapping["clause_key"] not in selected:
            continue
        fact = by_id[mapping["source_fact_id"]]
        pages = {e["page_index"] + 1 for e in fact["evidence"] if e.get("page_index") is not None and e.get("role") in {"value", "statement"}}
        clause = mapping["clause_key"]
        audited = {page for page in pages if (clause, page) in scopes}
        if not audited:
            outside.append(fact["source_fact_id"])
            continue
        fields = actual_fields(fact)
        predictions.append(dict(clause=clause, pages=audited, id=fact["source_fact_id"], fields=fields,
                                period=fields.get("reporting_period", [None]),
                                value=[fact["value"].get("value_raw", fact["value"].get("statement_raw"))],
                                unit=[fact["value"].get("unit_raw")]))

    alternatives = defaultdict(list)
    mismatches = defaultdict(list)
    for gi, gold in enumerate(expected):
        for pi, row in enumerate(predictions):
            if gold["clause"] != row["clause"] or gold["page"] not in row["pages"]:
                continue
            errors = [key for key in ("period", "value", "unit") if not supports(row[key], gold[key])]
            if not supports(row["fields"]["row"], gold.get("row_aliases", gold["row"])):
                errors.append("row")
            for key, accepted in {**gold["fields"], **gold.get("row_identity", {})}.items():
                if not supports(row["fields"].get(key, [None]), accepted):
                    errors.append(key)
            if errors:
                mismatches[gi].append((len(errors), pi, errors))
            else:
                alternatives[gi].append(pi)

    # Maximum one-to-one matching preserves same-valued rows with different entities.
    owner = {}
    def assign(gi, visited):
        for pi in alternatives[gi]:
            if pi in visited:
                continue
            visited.add(pi)
            if pi not in owner or assign(owner[pi], visited):
                owner[pi] = gi
                return True
        return False
    for gi in range(len(expected)):
        assign(gi, set())
    matched = set(owner.values())
    errors = []
    for gi, gold in enumerate(expected):
        if gi in matched:
            continue
        candidates = sorted(mismatches[gi])
        near = [row for row in predictions if row["clause"] == gold["clause"] and gold["page"] in row["pages"]]
        aliases = gold.get("row_aliases", [gold["row"]])
        def identifies_row(row):
            return supports(row["fields"]["row"], aliases) and all(
                supports(row["fields"].get(axis, [None]), accepted)
                for axis, accepted in gold.get("row_identity", {}).items()
            )
        same_row = [row for row in near if identifies_row(row)]
        same_cell = [row for row in same_row if supports(row["period"], gold["period"])]
        if not same_row:
            category = "row_not_identified"
        elif not same_cell:
            category = "period_missing"
        elif not any(supports(row["value"], gold["value"]) for row in same_cell):
            category = "wrong_printed_value"
        elif any(pi in owner for pi in alternatives[gi]):
            category = "separate_occurrence_missing"
        else:
            category = "unit_or_context_mismatch"
        # A printed value appearing under another header can also be a genuine repeat.
        # Only adjudicated unique values support a wrong-row or wrong-period attribution.
        if gold.get("unique_on_reviewed_page") and near and not any(
                supports(row["value"], gold["value"]) for row in same_cell):
            if any(supports(row["value"], gold["value"]) for row in near):
                category = "misbound_row_or_period"
        detail = dict(clause=gold["clause"], page=gold["page"], row=gold["row"], period=gold["period"],
                      row_identity=gold.get("row_identity", {}), category=category)
        if candidates:
            _, pi, differences = candidates[0]
            detail.update(nearest_prediction=predictions[pi]["id"], differing_fields=differences)
        errors.append(detail)
    def row_identity(row):
        return row["clause"], row["page"], row["row"], json.dumps(row.get("row_identity", {}), sort_keys=True)

    periods_per_row = Counter(row_identity(row) for row in expected)
    unidentified = Counter(row_identity(row) for row in errors if row["category"] == "row_not_identified")
    missing_rows = sum(count == periods_per_row[key] for key, count in unidentified.items())
    duplicate = sum(1 for pi in range(len(predictions)) if pi not in owner and any(pi in group for group in alternatives.values()))
    tp, fp, fn = len(matched), len(predictions)-len(matched), len(expected)-len(matched)
    audited_pages = {page for _, page in scopes}
    calls = [trace for trace in traces if audited_pages.intersection(i+1 for i in trace["page_indices"])]
    def cost(group):
        elapsed = [trace.get("telemetry", {}).get("elapsed_seconds") for trace in group]
        return sum(elapsed) if traces and all(t is not None for t in elapsed) else None

    seconds = cost(calls)
    return dict(run_id=bundle["run_id"], reviewed_clause_pages=len(scopes), complete_facts=tp,
                missing_or_incorrect=fn, incorrect_or_duplicate_predictions=fp, duplicates=duplicate,
                wholly_missing_rows=missing_rows,
                precision=tp/(tp+fp) if tp+fp else None, recall=tp/(tp+fn) if tp+fn else None,
                predictions_outside_review=len(outside), error_counts=dict(Counter(row["category"] for row in errors)),
                unmatched_reference=errors,
                run_calls=len(traces) if traces else None, run_provider_seconds=cost(traces),
                audited_page_calls=len(calls) if traces else None, audited_page_provider_seconds=seconds,
                calls_per_complete_fact=len(calls)/tp if tp and traces else None,
                seconds_per_complete_fact=seconds/tp if tp and seconds is not None else None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--calls", type=Path, help="Frozen directory of actual per-call page and telemetry JSON")
    args = parser.parse_args()
    reference, bundle = (json.loads(path.read_text()) for path in (args.reference, args.bundle))
    traces = [json.loads(path.read_text()) for path in args.calls.glob("*.json")] if args.calls else []
    print(json.dumps(score(reference, bundle, traces), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
