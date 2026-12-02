"""Score frozen extraction results against independently reviewed PDF cells. No model or service calls."""
import argparse
from collections import Counter, defaultdict, deque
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
            result[f"{key}.raw_text"] = [field.get("raw_text")]
    result["row"] = [fact.get("source_row_label")]
    return result


def align_cells(weights):
    """Maximize total credit in a sparse one-to-one assignment. A cell may remain unmatched."""
    owner = {}
    for start in weights:
        # The previous rows are already optimally assigned. An improvement starts
        # at the new row and ends at a free prediction or a displaced reference.
        queue = deque([start])
        gain = {start: 0}
        parent = {}
        best, end_row, end_prediction = 0, start, None
        while queue:
            gi = queue.popleft()
            if gain[gi] > best:
                best, end_row, end_prediction = gain[gi], gi, None
            for pi, weight in weights[gi].items():
                candidate = gain[gi] + weight
                previous = owner.get(pi)
                if previous is None:
                    if candidate > best:
                        best, end_row, end_prediction = candidate, gi, pi
                else:
                    candidate -= weights[previous][pi]
                    if candidate > gain.get(previous, float("-inf")):
                        gain[previous] = candidate
                        parent[previous] = gi, pi
                        queue.append(previous)
        if end_prediction is not None:
            owner[end_prediction] = end_row
        while end_row != start:
            end_row, pi = parent[end_row]
            owner[pi] = end_row
    return owner


def score_disclosures(expected, bundle, scopes):
    if any((row["clause"], row["page"]) not in scopes for row in expected):
        raise ValueError("A reference disclosure falls outside the reviewed pages")
    records = []
    for coverage in bundle.get("coverage", []):
        for marker in coverage.get("disclosure_observations", []):
            note_page = marker["page_index"] + 1
            row_index = marker.get("source_row_page_index")
            page = note_page if row_index is None else row_index + 1
            if (coverage["clause_key"], page) in scopes:
                records.append((coverage["clause_key"], page, note_page, marker))
    alternatives = defaultdict(dict)
    for gi, gold in enumerate(expected):
        for pi, (clause, page, note_page, marker) in enumerate(records):
            if (clause, page, marker["state"]) != (gold["clause"], gold["page"], gold["state"]):
                continue
            if not supports([marker.get("period_raw")], gold["period"]):
                continue
            if not supports([marker.get("source_row_label")], gold.get("row_aliases", gold["row"])):
                continue
            if "note_page" in gold and gold["note_page"] != note_page:
                continue
            if "statement" in gold and not supports([marker["statement_raw"]], gold["statement"]):
                continue
            if any(marker.get(key) != gold[key] for key in ("source_row_id", "source_column_id") if key in gold):
                continue
            alternatives[gi][pi] = 1
    used = align_cells(alternatives)
    tp = len(used)
    return dict(correct=tp, missing=len(expected)-tp, incorrect_or_duplicate=len(records)-tp,
                precision=tp/len(records) if records else None, recall=tp/len(expected) if expected else None)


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
        if mapping["clause_key"] not in selected:
            continue
        fact = by_id[mapping["source_fact_id"]]
        pages = {e["page_index"] + 1 for e in fact["evidence"] if e.get("page_index") is not None and e.get("role") in {"value", "statement"}}
        clause = mapping["clause_key"]
        audited = {page for page in pages if (clause, page) in scopes}
        if not audited:
            if mapping["match"] == "match":
                outside.append(fact["source_fact_id"])
            continue
        fields = actual_fields(fact)
        predictions.append(dict(clause=clause, relation=mapping["match"], pages=audited, id=fact["source_fact_id"], fields=fields,
                                period=fields.get("reporting_period", [None]),
                                value=[fact["value"].get("value_raw", fact["value"].get("statement_raw"))],
                                unit=[fact["value"].get("unit_raw")]))

    alternatives = defaultdict(list)
    transcriptions = defaultdict(list)
    with_context = defaultdict(list)
    mismatches = defaultdict(list)
    for gi, gold in enumerate(expected):
        for pi, row in enumerate(predictions):
            if gold["clause"] != row["clause"] or gold["page"] not in row["pages"]:
                continue
            errors = [key for key in ("period", "value", "unit") if not supports(row[key], gold[key])]
            if not supports(row["fields"]["row"], gold.get("row_aliases", gold["row"])):
                errors.append("row")
            for key, accepted in gold.get("row_identity", {}).items():
                if not supports(row["fields"].get(key, [None]), accepted):
                    errors.append(key)
            if not errors:
                transcriptions[gi].append(pi)
            for key, accepted in gold["fields"].items():
                if not supports(row["fields"].get(key, [None]), accepted):
                    errors.append(key)
            if not errors:
                with_context[gi].append(pi)
            if row["relation"] != "match":
                errors.append("relation")
            if errors:
                mismatches[gi].append((len(errors), pi, errors))
            else:
                alternatives[gi].append(pi)

    # A single strict match outweighs every possible gain at a lower tier.
    base = len(expected) + 1
    weights = {gi: dict.fromkeys(options, 1) for gi, options in transcriptions.items()}
    for gi, options in with_context.items():
        weights[gi].update(dict.fromkeys(options, base + 1))
    for gi, options in alternatives.items():
        weights[gi].update(dict.fromkeys(options, base * base + base + 1))
    captured = align_cells(weights)
    contextual = {pi: gi for pi, gi in captured.items() if pi in with_context[gi]}
    owner = {pi: gi for pi, gi in contextual.items() if pi in alternatives[gi]}
    matched = set(owner.values())
    complete_by_reference = {gi: pi for pi, gi in contextual.items()}
    transcription_by_reference = {gi: pi for pi, gi in captured.items()}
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
        if gi in complete_by_reference:
            category = "relation_" + predictions[complete_by_reference[gi]]["relation"]
        elif gi in transcription_by_reference:
            category = "context_mismatch"
        elif not same_row:
            category = "row_not_identified"
        elif not same_cell:
            category = "period_missing"
        elif not any(supports(row["value"], gold["value"]) for row in same_cell):
            category = "wrong_printed_value"
        elif transcriptions[gi]:
            category = "separate_occurrence_missing"
        else:
            category = "unit_mismatch"
        # A printed value appearing under another header can also be a genuine repeat.
        # Only adjudicated unique values support a wrong-row or wrong-period attribution.
        if gold.get("unique_on_reviewed_page") and near and not any(
                supports(row["value"], gold["value"]) for row in same_cell):
            if any(supports(row["value"], gold["value"]) for row in near):
                category = "misbound_row_or_period"
        detail = dict(clause=gold["clause"], page=gold["page"], row=gold["row"], period=gold["period"],
                      row_identity=gold.get("row_identity", {}), category=category)
        if category == "separate_occurrence_missing":
            detail["shared_predictions"] = [predictions[pi]["id"] for pi in transcriptions[gi]]
        elif candidates:
            preferred = complete_by_reference.get(gi, transcription_by_reference.get(gi))
            _, pi, differences = next((item for item in candidates if item[1] == preferred), candidates[0])
            detail.update(nearest_prediction=predictions[pi]["id"], differing_fields=differences)
        errors.append(detail)
    def row_identity(row):
        return row["clause"], row["page"], row["row"], json.dumps(row.get("row_identity", {}), sort_keys=True)

    periods_per_row = Counter(row_identity(row) for row in expected)
    unidentified = Counter(row_identity(row) for row in errors if row["category"] == "row_not_identified")
    missing_rows = sum(count == periods_per_row[key] for key, count in unidentified.items())
    duplicate = sum(1 for pi in range(len(predictions)) if pi not in owner and any(pi in group for group in alternatives.values()))
    target_predictions = sum(row["relation"] == "match" for row in predictions)
    tp, fp, fn = len(matched), target_predictions-len(matched), len(expected)-len(matched)
    audited_pages = {page for _, page in scopes}
    calls = [trace for trace in traces if audited_pages.intersection(i+1 for i in trace["page_indices"])]
    def cost(group):
        elapsed = [trace.get("telemetry", {}).get("elapsed_seconds") for trace in group]
        return sum(elapsed) if traces and all(t is not None for t in elapsed) else None

    seconds = cost(calls)
    report = dict(run_id=bundle["run_id"], reviewed_clause_pages=len(scopes), complete_facts=tp,
                reference_facts=len(expected), transcribed_cells=len(captured), cells_with_required_context=len(contextual),
                transcribed_by_relation=dict(Counter(predictions[pi]["relation"] for pi in captured)),
                missing_or_incorrect=fn, incorrect_or_duplicate_predictions=fp, duplicates=duplicate,
                wholly_missing_rows=missing_rows,
                precision=tp/(tp+fp) if tp+fp else None, recall=tp/(tp+fn) if tp+fn else None,
                predictions_outside_review=len(outside), error_counts=dict(Counter(row["category"] for row in errors)),
                unmatched_reference=errors,
                run_calls=len(traces) if traces else None, run_provider_seconds=cost(traces),
                audited_page_calls=len(calls) if traces else None, audited_page_provider_seconds=seconds,
                calls_per_complete_fact=len(calls)/tp if tp and traces else None,
                seconds_per_complete_fact=seconds/tp if tp and seconds is not None else None)
    if "disclosures" in reference:
        report["explicit_disclosures"] = score_disclosures(reference["disclosures"], bundle, scopes)
    return report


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
