from esg_contracts.evidence import ObjectSearchPage
"""Scientific counterexamples: provenance alone cannot make a digit a quantity."""
import pytest
from esg_contracts.evidence import TextEvidence, EvidenceFrame, EvidenceCell, EvidenceRow
from esg_contracts.facts import RunRequest, ReportedField
from esg_extraction.pipeline.engine import ExtractionBackbone
from esg_extraction.pipeline.adapters.artifacts import FileArtifactPort
from esg_document.document.literals import numeric_rows
from test_backbone import repository, documents, Model, quantitative, run_backbone
from test_organization import fact, mapping, reported


@pytest.mark.parametrize('text,raw,kind', [
    ('公司使用六氟化硫（SF6）气体设置报警装置。', '6', 'formula'),
    ('2由于子公司改进，氮氧化物排放量下降。', '2', 'footnote'),
    ('共有2家工厂实施监测。', '2', 'unresolved'),
    ('报告期排放0吨。', '0', 'measurement'),
    ('报告值为1-2吨。', '1-2', 'measurement'),
    ('2025年排放20吨。', '2025', 'date'),
])
def test_literal_typing_keeps_true_unitless_counts(text, raw, kind):
    rows = numeric_rows(TextEvidence(object_id='p', text=text, page_index=0))
    assert next(c for r in rows for c in r.cells if c.raw_text == raw).candidate_kind == kind


@pytest.mark.parametrize("unit,family,scale", [
    ("10,000 tce", "energy_tce", "10000"),
    ("10,000 kJ", "energy", "0.002777777780000"),
    ("10,000 m³", "volume", "10000"),
    ("Megaliters", "volume", "1000"),
])
def test_printed_scale_is_part_of_unit(unit, family, scale):
    from decimal import Decimal
    from esg_data.units import is_unit_expression, unit_dimension
    from esg_data.quantities import unit_scale
    assert is_unit_expression(unit)
    assert unit_scale(unit) == (family, Decimal(scale))
    assert unit_dimension(unit) is not None


@pytest.mark.parametrize("raw,unit,expected_unit,comparator,point,lower,upper", [
    ("66 million kWh", "kWh", "million kWh", "exact", "66", None, None),
    ("318 million", "liters", "million liters", "exact", "318", None, None),
    ("more than 7.5 million", "kilowatt hours (kWh)", "million kilowatt hours (kWh)", "greater_than", "7.5", "7.5", None),
    ("169 million", "million liters", "million liters", "exact", "169", None, None),
    ("between 1.2 and 2.35 MW", None, "MW", "range", None, "1.2", "2.35"),
    ("5% to 10%", None, "%", "range", None, "5", "10"),
    ("more than 17,000 people", None, "people", "greater_than", "17000", "17000", None),
    ("approximately 5.19 tonne", None, "tonne", "approx", "5.19", None, None),
    ("1.23 × 10⁶", None, None, "exact", "1230000", None, None),
    ("50+ million tCO2e", None, "million tCO2e", "at_least", "50", "50", None),
])
def test_parse_complete_printed_expressions(raw, unit, expected_unit, comparator, point, lower, upper):
    from decimal import Decimal
    from esg_data.literals import parse_printed_measure

    quantity, printed_unit = parse_printed_measure(raw, unit)
    assert printed_unit == expected_unit
    assert quantity["comparator"] == comparator
    assert tuple(quantity[field] for field in ("value", "lower", "upper")) == tuple(
        Decimal(field) if field is not None else None for field in (point, lower, upper)
    )
    assert parse_printed_measure("2 projects reused 111,800 tonnes")[0] is None
    assert parse_printed_measure("318 million", "thousand tons")[0] is None


@pytest.mark.parametrize("unit,expected,multiplier", [
    ("thousands m³", "cubic-metre", "1000"),
    ("thousand cubic meters (m³)", "cubic-metre", "1000"),
    ("100 million kWh", "megajoule", "360000000"),
    ("metric tons (t)", "tonne", "1"),
    ("kt", "tonne", "1000"),
    ("million liters", "cubic-metre", "1000"),
    ("kWh", "megajoule", "3.6"),
    ("GJ", "megajoule", "1000"),
    ("Gigajoules (GJ)", "megajoule", "1000"),
    ("million kilowatt hours (kWh)", "megajoule", "3600000"),
    ("tCO₂e", "tonne-co2e", "1"),
    ("Thousand metric tons CO2-eq", "tonne-co2e", "1000"),
    ("tCO₂", "tonne-co2", "1"),
    ("10,000 tce 万吨标准煤", "tonne-coal-equivalent", "10000"),
    ("hour/person", "hour/person", "1"),
    ("tCO2e/MWp", "tonne-co2e/watt-peak", "0.000001"),
    ("m3/RMB 10,000", "cubic-metre/cny", "0.0001"),
    ("mWh", "megajoule", "0.0000036"),
    ("ML", "cubic-metre", "1000"),
    ("mL", "cubic-metre", "0.000001"),
])
def test_standard_unit_scales_only_identified_units(unit, expected, multiplier):
    from decimal import Decimal
    from esg_data.quantities import standard_unit

    assert standard_unit(unit) == (expected, Decimal(multiplier))
    assert standard_unit("tons per person") is None
    assert standard_unit("tCO₂e / revenue") is None
    assert standard_unit("MT CO₂e/MW") is None
    assert standard_unit("metric tons (kg)") is None
    assert standard_unit("10,000 tons") is None


def test_parenthesized_scale_is_not_a_source_measurement():
    from esg_document.document.literals import numeric_rows
    from esg_contracts.evidence import TextEvidence
    source = TextEvidence(object_id="caption", page_index=71,
        text="Total Water Consumption(10,000 m³) Ultra-Pure Water Usage (10,000 m³)")
    assert all(cell.candidate_kind == "identifier" for row in numeric_rows(source) for cell in row.cells)
    actual = TextEvidence(object_id="statement",page_index=71,
        text="Total water consumption was 10,000 m³.")
    assert numeric_rows(actual)[0].cells[0].candidate_kind == "measurement"


def test_abbreviation_and_quoted_endings_keep_complete_source_sentences():
    from esg_data.text_search import sentence_ranges
    source = 'We follow U.S. standards and consult Dr. Lee. "We monitor emissions." We keep results.'
    parts = [source[start:end] for start,end in sentence_ranges(source)]
    assert parts == ['We follow U.S. standards and consult Dr. Lee. ', '"We monitor emissions." ', 'We keep results.']
    assert ''.join(parts) == source


def test_reference_column_survives_raw_table_fallback():
    from esg_document.document.evidence_service import reference_columns
    assert reference_columns({'c0':['Measure'], 'c1':['GRI'], 'c2':['NSF 457'], 'c3':['2024']}) == {'c1','c2'}


def test_superscript_notes_do_not_hide_measurement_words_or_change_unit_powers():
    from esg_data.literals import strip_text_footnotes
    from esg_document.document.search_ranking import phrase_score
    assert strip_text_footnotes("Recycled Water³") == "Recycled Water"
    assert strip_text_footnotes("水循环量³") == "水循环量"
    assert strip_text_footnotes("m³ and CO₂ and CO²") == "m³ and CO₂ and CO²"
    assert phrase_score(["recycled water"], "Recycled Water³") > 0
    assert phrase_score(["recycled water"], "Recycled Water3") == 0


def test_newline_separates_figure_labels_from_printed_quantities():
    from esg_contracts.evidence import TextEvidence
    from esg_document.document.literals import numeric_rows
    source=TextEvidence(object_id='figure',page_index=20,text='Total\n4.477 百萬立方米')
    row=numeric_rows(source)[0]
    assert row.cells[0].candidate_kind=='measurement'
    assert row.cells[0].raw_text=='4.477' and row.unit_raw=='百萬立方米'
    assert row.unit_sources[0].text==source.text


@pytest.mark.parametrize("label,raw,unit,attributes,relation,scope", [
    ("Total water consumption in areas at water risk (incl. areas of high-water stress)",
     "1,391,169", "cubic meters", {}, "match", "risk_area"),
    ("Total water consumption", "5,072,354", "cubic meters", {}, "uncertain", None),
    ("Total water consumption", "32", "m³", {"water_risk_scope": "缺水地区", "water_risk_class": "当地分级C"},
     "match", "risk_area"),
    ("Water consumed across all locations", "500", "m³", {}, "different", "all_areas"),
    ("Water consumption in water stress areas", "58", "%", {}, "different", "risk_area"),
    ("Water withdrawal in areas of extremely high baseline water stress", "13.91", "million m³", {},
     "different", "risk_area"),
    ("Number of facilities in water-stressed areas", "6", "sites", {}, "different", "risk_area"),
    ("Drainage at places of high baseline water stress", "0", "m³", {}, "different", "risk_area"),
])
def test_water_risk_volume_is_bound_to_the_printed_scope(documents, repository, label, raw, unit,
                                                         attributes, relation, scope):
    from esg_extraction.pipeline.engine import _fact

    clause = repository.get("E3-4_02")
    fact, link = _fact(documents.document("ir-example"), clause, 0, {
        "label": label, "value": raw, "unit": unit, "attributes": attributes, "period": "2024",
        "relation": "match", "scope_ids": [clause.output_scopes[0].scope_id],
    }, True)
    assert fact.value.value_raw == raw and link.match == relation
    assert bool(link.scope_ids) == (relation == "match")
    field = fact.identity.dimensions.get("water_risk_scope")
    assert (field.value if field else None) == scope
    if "water_risk_class" in attributes:
        assert fact.identity.dimensions["water_risk_class"].raw_text == attributes["water_risk_class"]


@pytest.mark.parametrize("label,attributes,expected", [
    ("Water withdrawals - Solar - Wafer", {}, "wafer"),
    ("Water withdrawals - Wafer", {}, "wafer"),
    ("Water withdrawals - Cell", {}, "cell"),
    ("取水量 - 光伏组件", {}, "module"),
    ("Water withdrawals - Total", {}, None),
    ("Total withdrawals for cell and module manufacturing", {}, None),
    ("Water withdrawals - Specialty glass", {"production_stage": "Specialty glass"}, "Specialty glass"),
])
def test_water_withdrawals_keep_the_reported_production_stage(documents, repository, label, attributes, expected):
    from esg_extraction.pipeline.engine import _fact

    clause = repository.get("E3-4_11")
    fact, mapping = _fact(documents.document("ir-example"), clause, 0, {
        "label":label, "value":"1,429", "unit":"thousand m³", "period":"2017", "attributes":attributes,
        "relation":"match", "scope_ids":[clause.output_scopes[0].scope_id],
    }, True)
    stage = fact.identity.dimensions.get("production_stage")
    assert (stage.value if stage else None) == expected
    if stage:
        assert stage.raw_text == attributes.get("production_stage", label)
    assert fact.source_row_label == label and fact.value.value_raw == "1,429"
    if expected in {"wafer", "cell", "module"}:
        assert fact.identity.aggregation_role.value == "member"
        assert mapping.match == "different" and not mapping.scope_ids
        assert [(v.axis, v.reported, v.expected) for v in mapping.scope_differences] == [("aggregation_role", "member", "total")]


@pytest.mark.parametrize("label,reported,role,relation", [
    ("Total water withdrawals", "total", "total", "match"),
    ("Regional water withdrawals", "breakdown", "member", "different"),
    ("地方取水量", None, None, "match"),
])
def test_withdrawal_aggregation_uses_the_stated_role(documents, repository, label, reported, role, relation):
    from esg_extraction.pipeline.engine import _fact

    clause = repository.get("E3-4_11")
    fact, link = _fact(documents.document("ir-example"), clause, 0, {
        "label":label, "value":"8,418", "unit":"thousand m³", "period":"2020",
        "attributes":{"aggregation_role":reported} if reported else {},
        "relation":"match", "scope_ids":[clause.output_scopes[0].scope_id],
    }, True)
    assert fact.identity.aggregation_role.value == role and link.match == relation
    assert bool(link.scope_ids) == (relation == "match")


def test_business_unit_annual_table_keeps_ambiguous_cells_and_other_tables_separate(repository):
    from esg_extraction.pipeline.page_reading import AnnualPage

    title = "Water Withdrawal by Each BU"
    page = AnnualPage(f"{title} (unit: 10,000 tons)\nBUs 2022 2023\nCell 4 8\nModule 4 9\n"
                      "Electricity by Each BU (unit: MWh)\nBUs 2022 2023\nCell 4 6")
    clause = repository.get("E3-4_11")
    rows = page.declared({clause.clause_key:clause})
    assert [(r["label"],r["row_ref"]) for r in rows] == [("Cell","line-3"),("Module","line-4")]
    item = {"clause_key":clause.clause_key, "label":title, "period":"2022", "value":"4", "unit":"10,000 tons"}
    assert page.match(item,rows) is None
    assert page.match({**item, "row_ref":"line-3"},rows)["label"] == "Cell"
    assert page.match({**item, "label":None, "row_ref":"line-3"},rows)["label"] == "Cell"
    assert page.match({**item, "label":None, "row_ref":"line-7"},rows) is None
    assert page.match({**item, "row_ref":"line-7"},rows) is None
    assert page.match({**item, "row_ref":"line-3", "value":"9"},rows) is None
    assert page.match({**item, "attributes":{"business_segment":"Module"}},rows)["row_ref"] == "line-4"
    assert page.match({**item, "label":"Electricity by Each BU", "unit":"MWh"},rows)["row_ref"] == "line-7"
    assert page.match({**item, "label":"Cell"},rows)["row_ref"] == "line-3"
    group = {"clause_key":clause.clause_key, "label":title, "measurements":[
        {"period":"2022","value":"4"}, {"period":"2023","value":"9"}]}
    assert page.match(group,rows)["label"] == "Module"


def test_duplicate_business_unit_table_names_require_physical_reference():
    from esg_extraction.pipeline.page_reading import AnnualPage

    title = "Water Withdrawal by Each BU"
    page = AnnualPage(f"{title}\nBUs 2020 2021\nCell 4 8\n{title}\nBUs 2020 2021\nCell 4 9")
    item = {"label":title,"period":"2021","value":"9"}
    assert page.match(item,business_units=True) is None
    assert page.match({**item,"row_ref":"line-6"},business_units=True)["label"] == "Cell"


def test_business_unit_repair_selects_unread_numeric_cells_without_filling_slashes(repository):
    from esg_extraction.pipeline.page_reading import AnnualPage, missing_annual_periods

    title = "Water Withdrawal by Each BU"
    page = AnnualPage(f"{title}\nBUs 2022 2023\nCell 4 8\nOthers / 4")
    clause = repository.get("E3-4_11")
    rows = page.declared({clause.clause_key:clause})
    given = [{"clause_key":clause.clause_key,"label":title,"period":"2022","value":"4"}]
    missing = missing_annual_periods(given,page,{clause.clause_key},rows)
    assert {r["label"]:r["periods"] for r in missing} == {"Cell":["2023"],"Others":["2023"]}
    given += [{"clause_key":clause.clause_key,"label":title,"period":"2023","value":v} for v in ("8","4")]
    assert missing_annual_periods(given,page,{clause.clause_key},rows) == []


def test_business_unit_source_and_total_keep_actual_label_and_evidence(documents,repository):
    from esg_extraction.pipeline.engine import _fact
    from esg_extraction.pipeline.page_reading import AnnualPage

    caption = "Water Withdrawal by Each BU"
    text = f"{caption} (unit: 10,000 tons)\nBUs 2022 2023\nModule 34 44\nTotal 100 120"
    page = AnnualPage(text,page_index=2)
    clause = repository.get("E3-4_11")
    for value,label,role in (("44","Module","member"),("120","Total","total")):
        item = {"label":caption, "period":"2023","value":value,"unit":"10,000 tons","relation":"match",
                "attributes":{"production_stage":label}}
        row = page.match(item,business_units=True)
        fact, mapping = _fact(documents.document("ir-example"),clause,2,item,True,text,row)
        assert fact.source_row_label == label and fact.value.value_raw == value
        assert fact.identity.aggregation_role.value == role and fact.identity.aggregation_role.raw_text == label
        assert "production_stage" not in fact.identity.dimensions
        if label == "Total":
            assert "business_segment" not in fact.identity.dimensions and mapping.match == "match"
        else:
            segment = fact.identity.dimensions["business_segment"]
            assert segment.raw_text == segment.value == label and mapping.match == "different"
            assert segment.evidence[0].row_id == "line-3"
            assert not mapping.scope_ids and [(v.axis,v.reported,v.expected) for v in mapping.scope_differences] == [
                ("aggregation_role","member","total")]
        assert {e.role for e in fact.evidence} == {"value","column_header","table","row"}
        for e in fact.evidence:
            if e.char_start is not None:
                assert text[e.char_start:e.char_end] == e.excerpt
    item = {"label":caption, "period":"2023","value":"44","unit":"10,000 tons","attributes":{"aggregation_role":"share"}}
    fact,_ = _fact(documents.document("ir-example"),clause,2,item,True,text,page.match(item,business_units=True))
    assert fact.identity.aggregation_role.value == "share"


def test_business_unit_physical_frame_binds_cell_and_source_columns(documents,repository):
    from esg_extraction.pipeline.engine import _fact
    from esg_extraction.pipeline.page_reading import AnnualPage

    def part(key, text):
        return TextEvidence(object_id=key,object_type="cell",page_index=2,text=text)
    caption = "Water Withdrawal by Each BU"
    headers = {key:[part("heading-"+key,label)] for key,label in (("c0","BUs"),("c1","2022"),("c2","2023"))}
    row = EvidenceRow(row_id="r4",label="Cell",label_sources=[part("r4c0","Cell")],row_role="data",
        context_columns={"c0":part("r4c0","Cell")},cells=[
            EvidenceCell(page_index=2,cell_id="r4c1",column_id="c1",raw_text="4"),
            EvidenceCell(page_index=2,cell_id="r4c2",column_id="c2",raw_text="8")])
    frame = EvidenceFrame(object_id="table-a",kind="table",page_index=2,title=caption,
        title_sources=[part("caption",caption)],column_sources=headers,rows=[row],digest="table-a")
    for text in ("",caption+"\nBUs 2022 2023\nCell 4 8"):
        p=AnnualPage(text,[frame],page_index=2)
        item={"label":caption,"period":"2023","unit":"m³","value":"8","relation":"match"}
        source=p.match(item,business_units=True)
        assert source["row_ref"] == "table-a/r4"
        fact,_ = _fact(documents.document("ir-example"),repository.get("E3-4_11"),2,item,True,text,source)
        assert fact.source_row_label == "Cell" and "production_stage" not in fact.identity.dimensions
        assert fact.identity.dimensions["business_segment"].evidence[0].object_id == "r4c0"
        assert {e.object_id for e in fact.evidence} >= {"r4c2","heading-c2","r4c0","heading-c0","caption"}
    legacy = frame.model_copy(update={"rows":[row.model_copy(update={"context_columns":{}})]})
    source = AnnualPage("",[legacy],page_index=2).match(item,business_units=True)
    assert source["member_table"]["scope_source"]["object_id"] == "r4c0"
    frame = frame.model_copy(update={
        "column_sources":{**headers,"c3":[part("heading-stage","Production stage")]},
        "rows":[row.model_copy(update={"context_columns":{**row.context_columns,"c3":part("r4c3","Cell")}})]})
    source = AnnualPage("",[frame],page_index=2).match(item,business_units=True)
    fact,_ = _fact(documents.document("ir-example"),repository.get("E3-4_11"),2,item,True,"",source)
    assert fact.identity.dimensions["business_segment"].value == "Cell"
    assert fact.identity.dimensions["production_stage"].value == "cell"
