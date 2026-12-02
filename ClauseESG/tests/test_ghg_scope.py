"""Distinct measurements in one sentence need a value-specific scope label."""
from pathlib import Path
import pytest
from esg_clauses.repository import ClauseRepository
from esg_clauses.reading import check_reading, printed_scope_axes


@pytest.fixture
def clauses():
    return ClauseRepository(Path(__file__).resolve().parents[1] / "clauses")


def test_absolute_scope1_row_topic_keeps_narrower_topics_and_measurement_units(clauses):
    clause = clauses.get("E1-6_07")

    def topic(label, unit, supplied=None):
        attributes = {"source_row_topic": supplied} if supplied else {}
        axes, _ = printed_scope_axes(clause, label, attributes, unit)
        return axes.get("source_row_topic")

    for label, unit in (("Scope 1 GHG Emissions (Metric Tons CO2eq)", "Metric Tons CO2eq"),
                        ("Scope 1: Direct GHG emissions", "tCO2e"), ("Direct Emissions", "tonnes of CO2e"),
                        ("Direct (Scope 1) GHG emissions - Total", "10,000 tCO2e"),
                        ("Scope 1 Total GHG emissions", "tCO2e"),
                        ("范围一温室气体排放量", "吨二氧化碳当量")):
        assert topic(label, unit) == (label, "direct_ghg_emissions")
    assert topic("Scope 1 GHG Emissions", "tCO2e", "Polysilicon") is None
    for legacy in ({"value": "Polysilicon"}, ["Polysilicon"]):
        assert topic("Scope 1 GHG Emissions", "tCO2e", legacy) is None
    assert topic("Direct Emissions", "tonnes") is None
    assert topic("Scope 1 GHG Emissions", "tCO2e/MW") is None
    for label in ("Scope 1 and 2 GHG Emissions", "Scope 1 emissions reduction",
                  "Scope 1 emissions from polysilicon", "Direct (Scope 1) GHG emissions - Stationary combustion sources"):
        assert topic(label, "tCO2e") is None


CANADIAN_SENTENCE = (
    "In 2022, our total scope 1 direct GHG emissions were 75,647 tCO ₂ e, "
    "or tons of CO ₂ equivalent, and scope 2 indirect GHG emissions were "
    "1,213,638 tCO ₂ e."
)


@pytest.mark.parametrize("key", ["E1-6_07", "E1-6_09"])
def test_parallel_scope_measurements_require_review(clauses, key):
    result = check_reading(clauses.get(key), CANADIAN_SENTENCE, None,
        "tCO2e", "ghg-emissions")
    assert result.ok and result.status == "review"
    assert "ghg_scope_ambiguous" in result.flags


@pytest.mark.parametrize("label,matched", [
    ("our total scope 1 direct GHG emissions were 75,647 tCO ₂ e", "E1-6_07"),
    ("scope 2 indirect GHG emissions were 1,213,638 tCO ₂ e", "E1-6_09"),
])
def test_literal_measurement_subclauses_preserve_their_own_scope(clauses, label, matched):
    for key in ("E1-6_07", "E1-6_09"):
        result = check_reading(clauses.get(key), label, None, "tCO2e", "ghg-emissions")
        assert result.ok == (key == matched)
        assert "ghg_scope_ambiguous" not in result.flags
        if result.ok:
            assert result.status is None


@pytest.mark.parametrize("key,label", [
    ("E1-6_07", "Direct GHG emissions"),
    ("E1-6_09", "Indirect GHG emissions"),
    ("E1-6_11", "Other indirect GHG emissions"),
    ("E1-6_11", "Indirect emissions (Scope 3)"),
    ("E1-6_11", "(Scope 3) Indirect emissions"),
    ("E1-6_11", "Other indirect GHG emissions (Scope 3)"),
    ("E1-6_11", "Indirect emissions（Scope 3）"),
])
def test_overlapping_vocabulary_aliases_do_not_create_another_scope(clauses, key, label):
    result = check_reading(clauses.get(key), label, None, "tCO2e", "ghg-emissions")
    assert result.ok
    assert "ghg_scope_ambiguous" not in result.flags


@pytest.mark.parametrize("key", ["E1-6_07", "E1-6_09"])
def test_explicit_parenthetical_scope_does_not_match_another_scope(clauses, key):
    result = check_reading(clauses.get(key), "Indirect emissions (Scope 3)",
        None, "tCO2e", "ghg-emissions")
    assert not result.ok


@pytest.mark.parametrize("key", ["E1-6_07", "E1-6_09"])
def test_parentheses_keep_independent_scope_measurements_distinct(clauses, key):
    result = check_reading(clauses.get(key),
        "Direct emissions (Scope 1) were 100 tCO2e and "
        "Indirect emissions (Scope 2) were 200 tCO2e",
        None, "tCO2e", "ghg-emissions")
    assert result.ok and result.status == "review"
    assert "ghg_scope_ambiguous" in result.flags


@pytest.mark.parametrize("key", ["E1-6_09", "E1-6_11"])
def test_scope_two_and_three_in_one_measurement_label_require_review(clauses, key):
    result = check_reading(clauses.get(key),
        "Scope 2 emissions were 100 tCO2e while Scope 3 emissions were 200 tCO2e",
        None, "tCO2e", "ghg-emissions")
    assert result.ok and "ghg_scope_ambiguous" in result.flags
    assert result.status == "review"


@pytest.mark.parametrize("key", ["E1-6_07", "E1-6_09", "E1-6_11"])
def test_combined_scope_rejection_is_preserved(clauses, key):
    result = check_reading(clauses.get(key), "Scope 1+2+3 GHG emissions",
        None, "tCO2e", "ghg-emissions")
    assert not result.ok and result.status == "rejected"


@pytest.mark.parametrize("key", ["E1-6_09", "E1-6_10"])
def test_parallel_scope_two_methods_keep_the_existing_review_reason(clauses, key):
    result = check_reading(clauses.get(key),
        "Scope 2 emissions, calculated using the location-based and market-based methods, "
        "were 1,788,759 tCO2e and 1,576,842 tCO2e, respectively.",
        None, "tCO2e", "ghg-emissions")
    assert result.ok and result.status == "review"
    assert "scope2_method_ambiguous" in result.flags
    assert "ghg_scope_ambiguous" not in result.flags


@pytest.mark.parametrize("label", [
    "Scope 1: Direct GHG emissions", "Direct (Scope 1) GHG emissions",
    "Direct greenhouse gas emissions (Scope 1)", "Scope I", "範疇一直接溫室氣體排放量",
])
def test_complete_scope_label_supplies_only_the_missing_printed_axis(clauses, label):
    clause = clauses.get("E1-6_07")
    assert printed_scope_axes(clause, label, {}) == ({"ghg_scope": (label, "scope_1")}, [])
    assert printed_scope_axes(clause, label, {"ghg_scope": "group-reported context"}) == ({}, [])


@pytest.mark.parametrize("label", [
    "Total GHG emissions (Scope 1 + Scope 2)", "Scope 1, 2, and 3 emissions",
    "Net Scope 1 emissions after offsets", "Scope 1 emissions reduction target",
    "Projected Scope 1 emissions", "Scope 1 greenhouse gas emissions per unit of output",
    "Scope 2 indirect emissions", "Scope 3 other indirect emissions", "Direct emissions",
    "Other direct emissions", "範疇一及二排放量", "範疇一碳排放量同比降幅",
])
def test_other_labels_do_not_supply_or_require_a_scope(clauses, label):
    assert printed_scope_axes(clauses.get("E1-6_07"), label, {}) == ({}, [])
