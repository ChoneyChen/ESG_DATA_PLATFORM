"""The evaluation itself must preserve same-valued rows and fiscal periods."""
from score_page_reading import score


def test_independent_reference_cannot_credit_one_factory_for_another():
    def gold(row, period):
        return dict(clause="test", page=7, row=row, period=period, value="0", unit="kg", fields={"site":row})
    def prediction(fid, row, period):
        return {"source_fact_id":fid, "source_row_label":row, "evidence":[{"role":"value","page_index":6}],
                "value":{"kind":"quantitative","value_raw":"0","unit_raw":"kg"},
                "identity":{"reporting_period":{"state":"stated","value":period},
                            "dimensions":{"site":{"state":"stated","value":row}}}}
    reference={"source_sha256":"pdf","reviewed_pages":[{"clause":"test","page":7}],
               "facts":[gold("A","FY 2023/24"),gold("B","FY 2023/24"),gold("A","FY 2024/25")]}
    facts=[prediction("a","A","FY 2023/24"),prediction("duplicate","A","FY 2023/24")]
    bundle={"document":{"source_sha256":"pdf"},"run_id":"run","facts":facts,
            "clause_mappings":[{"source_fact_id":f["source_fact_id"],"match":"match","clause_key":"test"} for f in facts]}
    report=score(reference,bundle,[])
    assert (report["complete_facts"],report["duplicates"],report["precision"],report["recall"]) == (1,1,0.5,1/3)
    assert report["error_counts"]=={"row_not_identified":1,"period_missing":1}


def reference_cell(row, boundary, **overrides):
    cell = dict(clause="water", page=7, row=row, period="2024", value="10", unit="ML",
                fields={"reporting_boundary": boundary})
    return {**cell, **overrides}


def observed_cell(fact_id, row, boundary, relation="match", period="2024"):
    fact = {
        "source_fact_id": fact_id,
        "source_row_label": row,
        "evidence": [{"role": "value", "page_index": 6}],
        "value": {"value_raw": "10", "unit_raw": "ML"},
        "identity": {
            "reporting_period": {"state": "stated", "value": period},
            "reporting_boundary": {"state": "stated", "value": boundary},
        },
    }
    mapping = {"clause_key": "water", "source_fact_id": fact_id, "match": relation}
    return fact, mapping


def evaluate(cells, observations, *, disclosures=None, markers=()):
    reference = {"source_sha256": "pdf", "reviewed_pages": [{"clause": "water", "page": 7}],
                 "facts": cells}
    if disclosures is not None:
        reference["disclosures"] = disclosures
    bundle = {
        "document": {"source_sha256": "pdf"},
        "run_id": "run",
        "facts": [fact for fact, mapping in observations],
        "clause_mappings": [mapping for fact, mapping in observations],
        "coverage": [{"clause_key": "water", "disclosure_observations": markers}],
    }
    return score(reference, bundle, [])


def test_transcriptions_cannot_replace_the_only_complete_observation():
    cells = [
        reference_cell("Withdrawals", "Group", row_aliases=["Withdrawals", "Intake"]),
        reference_cell("Intake", "Plant"),
    ]
    observations = [
        observed_cell("intake", "Intake", "Group"),
        observed_cell("withdrawals", "Withdrawals", "Unknown"),
    ]
    result = evaluate(cells, observations)
    assert result["complete_facts"] == 1
    assert result["cells_with_required_context"] == 1
    assert result["transcribed_cells"] == 1


def test_equally_complete_alternative_can_free_a_transcription():
    cells = [
        reference_cell("Withdrawals", "Group", row_aliases=["Withdrawals", "Intake"]),
        reference_cell("Intake", "Plant"),
    ]
    observations = [
        observed_cell("intake", "Intake", "Group"),
        observed_cell("withdrawals", "Withdrawals", "Group"),
    ]
    result = evaluate(cells, observations)
    assert (result["complete_facts"], result["cells_with_required_context"], result["transcribed_cells"]) == (1, 1, 2)
    error, = result["unmatched_reference"]
    assert (error["row"], error["category"], error["nearest_prediction"]) == ("Intake", "context_mismatch", "intake")


def test_relation_diagnostics_use_the_same_assignment_as_strict_scoring():
    cells = [
        reference_cell("Withdrawals", "Group", row_aliases=["Withdrawals", "Intake"]),
        reference_cell("Intake", "Group"),
    ]
    observations = [
        observed_cell("intake", "Intake", "Group"),
        observed_cell("withdrawals", "Withdrawals", "Group", "uncertain"),
    ]
    for ordered in (observations, observations[::-1]):
        result = evaluate(cells, ordered)
        assert (result["complete_facts"], result["cells_with_required_context"]) == (1, 2)
        error, = result["unmatched_reference"]
        assert (error["row"], error["category"], error["nearest_prediction"]) == (
            "Withdrawals", "relation_uncertain", "withdrawals")


def test_uncertain_and_different_preserve_transcriptions_without_target_credit():
    for relation in ("uncertain", "different"):
        cells = [reference_cell("Withdrawals", "Group"), reference_cell("Consumption", "Plant")]
        observations = [
            observed_cell("withdrawals", "Withdrawals", "Group", relation),
            observed_cell("consumption", "Consumption", "Unknown", relation),
        ]
        result = evaluate(cells, observations)
        assert (result["complete_facts"], result["cells_with_required_context"], result["transcribed_cells"]) == (0, 1, 2)
        assert result["transcribed_by_relation"] == {relation: 2}
        assert result["precision"] is None and result["recall"] == 0
        assert result["incorrect_or_duplicate_predictions"] == 0
        relation_only, missing_boundary = result["unmatched_reference"]
        assert (relation_only["category"], relation_only["differing_fields"]) == ("relation_" + relation, ["relation"])
        assert missing_boundary["category"] == "context_mismatch"
        assert set(missing_boundary["differing_fields"]) == {"reporting_boundary", "relation"}


def test_repeated_reference_requires_a_second_occurrence_despite_uncertain_relation():
    cells = [reference_cell("Consumption", "Group"), reference_cell("Consumption", "Group")]
    observations = [observed_cell("single", "Consumption", "Group", "uncertain")]
    result = evaluate(cells, observations)
    assert (result["complete_facts"], result["cells_with_required_context"], result["transcribed_cells"]) == (0, 1, 1)
    assert result["error_counts"] == {"relation_uncertain": 1, "separate_occurrence_missing": 1}


def test_cross_page_notes_and_legacy_same_page_notes_match_their_own_periods():
    base = dict(clause="water", page=7, row="Withdrawals", state="not_available", statement="Data unavailable.")
    expected = [
        {**base, "period": "2024", "note_page": 9},
        {**base, "period": "2023", "note_page": 7},
    ]
    marker = dict(source_row_label="Withdrawals", state="not_available", statement_raw="Data unavailable.")
    cross_page = {**marker, "period_raw": "2024", "page_index": 8, "source_row_page_index": 6}
    legacy = {**marker, "period_raw": "2023", "page_index": 6}
    wrong_page = {**cross_page, "page_index": 7}
    wrong_year = {**cross_page, "period_raw": "2022"}
    outside = {**cross_page, "source_row_page_index": 5}
    result = evaluate([], [], disclosures=expected, markers=[cross_page, cross_page, legacy, wrong_year, wrong_page, outside])
    assert result["explicit_disclosures"] == dict(correct=2, missing=0, incorrect_or_duplicate=3, precision=2/5, recall=1)
    missed = evaluate([], [], disclosures=expected, markers=[legacy, wrong_page, wrong_year])
    assert missed["explicit_disclosures"] == dict(correct=1, missing=1, incorrect_or_duplicate=2, precision=1/3, recall=0.5)


def test_empty_reference_and_no_predictions_keep_zero_denominators_undefined():
    result = evaluate([], [], disclosures=[])
    assert result["transcribed_by_relation"] == {}
    assert result["precision"] is None and result["recall"] is None
    assert result["calls_per_complete_fact"] is None and result["seconds_per_complete_fact"] is None
    assert result["explicit_disclosures"] == dict(correct=0, missing=0, incorrect_or_duplicate=0,
                                                  precision=None, recall=None)


def test_correct_role_code_and_its_printed_basis_can_be_scored_separately():
    cell = reference_cell("Consumption", "Group")
    cell["fields"].update({"value_role": "actual", "value_role.raw_text": "Historical performance"})
    fact, link = observed_cell("actual", "Consumption", "Group")
    fact["identity"]["value_role"] = {"state": "stated", "value": "actual", "raw_text": "0"}
    result = evaluate([cell], [(fact, link)])
    error, = result["unmatched_reference"]
    assert error["differing_fields"] == ["value_role.raw_text"]
    assert result["transcribed_cells"] == 1 and result["complete_facts"] == 0
    fact["identity"]["value_role"]["raw_text"] = "Historical performance"
    assert evaluate([cell], [(fact, link)])["complete_facts"] == 1


def test_same_label_and_year_on_different_physical_rows_or_columns_do_not_share_a_note():
    gold = dict(clause="water", page=7, row="Withdrawals", period="2020", state="not_disclosed",
                statement="N/D", note_page=9, source_row_id="row-1", source_column_id="column-3")
    marker = dict(source_row_page_index=6, page_index=8, source_row_label="Withdrawals",
                  period_raw="2020", state="not_disclosed", statement_raw="N/D",
                  source_row_id="row-1", source_column_id="column-3")
    other_cells = [{**marker, "source_row_id": "row-2"}, {**marker, "source_column_id": "column-2"}]
    wrong = evaluate([], [], disclosures=[gold], markers=other_cells)
    assert wrong["explicit_disclosures"] == dict(correct=0, missing=1, incorrect_or_duplicate=2,
                                                 precision=0, recall=0)
    mixed = evaluate([], [], disclosures=[gold], markers=[*other_cells, marker])
    assert mixed["explicit_disclosures"] == dict(correct=1, missing=0, incorrect_or_duplicate=2,
                                                 precision=1/3, recall=1)
