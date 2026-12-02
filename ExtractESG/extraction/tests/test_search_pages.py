import json
import pytest
from esg_contracts.evidence import PDFPageText, SearchIntent
from esg_contracts.facts import RunRequest, PipelineBudget
from esg_extraction.pipeline.adapters.artifacts import FileArtifactPort
from test_backbone import documents, repository, quantitative, Model, run_backbone
from esg_extraction.pipeline.page_planning import page_plan


def rank(repository, clause_key, texts):
    pages = [PDFPageText(page_index=i, text=text) for i, text in enumerate(texts)]
    plan = {}
    jobs, _ = page_plan(pages, {clause_key: repository.get(clause_key)}, 1, record=plan.__setitem__)
    return jobs[0][0], plan[clause_key]["pages"]


def test_printed_energy_label_with_unit_precedes_scattered_terms_and_intensity(repository):
    page, rows = rank(repository, "E1-5_01", [
        "Energy use and total energy consumption are discussed in this section.",
        "Total energy consumption intensity (GJ) 47 32",
        "Total energy consumption (GJ) 2,002,393 2,701,707",
    ])
    assert page == 2 and rows[2]["basis"] == "printed_label"
    assert rows[2]["terms"] == ["Total energy consumption"]
    assert rows[1]["basis"] != "printed_label"


def test_quantitative_phrase_precedes_document_wide_words(repository):
    page, rows = rank(repository, "E1-6_07", [
        "Our emissions approach. The scope will be discussed. Direct action on greenhouse gas. One business.",
        "In 2024, our total scope 1 emissions were reduced.",
    ])
    assert page == 1 and rows[0]["basis"] == "word_group"
    assert rows[1]["basis"] == "phrase"


@pytest.mark.parametrize(("key", "unrelated", "disclosure", "term"), [
    ("E2-4_03", "Supplier code of conduct and our governance body", "COD and BOD5 from wastewater", "COD"),
    ("E2-4_02", "Sustainable development. Staff advocate for green jobs.", "Fine dust (PM10) and VOCs", "PM"),
    ("E1-6_07", "Indirect emissions. Business scope includes recycling.", "Direct emissions (scope I)", "Direct emissions"),
])
def test_latin_codes_and_scope_names_match_printed_words(repository, key, unrelated, disclosure, term):
    page, rows = rank(repository, key, [unrelated, disclosure])
    assert page == 1 and rows[0]["basis"] != "phrase"
    assert term in rows[1]["terms"]


def test_clause_declared_compound_is_an_accepted_spelling(repository):
    _, rows = rank(repository, "E3-4_12", ["Industrial wastewater discharge volume"])
    assert {"water discharge", "wastewater discharge"} <= set(rows[0]["terms"])


def test_total_withdrawal_precedes_a_business_unit_breakdown(repository):
    page, rows = rank(repository, "E3-4_11", [
        "Water Withdrawal by Each BU (unit: 10,000 tons)\nBUs 2022 2023\nCell 1753.92 3763.88\nOthers 38.53 69.61",
        "Total water withdrawal 3447.07 6214.60",
    ])
    assert page == 1 and rows[1]["basis"] == "printed_label"
    assert not rows[0]["annual_row"]


def test_printed_total_within_business_unit_table_keeps_annual_priority(repository):
    _, rows = rank(repository, "E3-4_11", [
        "Water Withdrawal by Each BU (unit: 10,000 tons)\nBUs 2022 2023\nCell 12 18\nOthers 8 12\nTotal 20 30",
    ])
    assert rows[0]["annual_row"]


def test_printed_quantity_after_vocab_needs_compatible_unit(repository):
    page, rows = rank(repository, "E3-4_01", [
        "Water consumption accounted for 47% of all operations.",
        "303-5 Water consumption 5,544 thousand cubic meters (m³)",
    ])
    assert page == 1 and rows[1]["basis"] == "vocabulary_value_row"
    assert "5,544 thousand cubic meters" in rows[1]["terms"]
    assert rows[0]["basis"] != "vocabulary_value_row"


def test_wrapped_metric_and_compatible_unit_identify_the_printed_table_label(repository):
    page, rows = rank(repository, "E3-4_11", [
        "Total Water\r\nWithdrawals (%)\r\nManufacturing\r\n12 14",
        "Total Water Withdrawals (%) 12 14",
        "Total Water\r\nWithdrawals (million\r\nliters)\r\nManufacturing\r\n4,673 5,429",
    ])
    assert page == 2 and rows[2]["terms"] == ["Total Water Withdrawals"]
    assert rows[2]["basis"] == "printed_label"
    assert all(row["basis"] != "printed_label" for row in rows[:2])


def add_sources(documents):
    path=documents.resolve('ir-example')/'page.json'
    body=json.loads(path.read_text())
    body['blocks'].extend({'block_id':f'quantity-{i}','block_type':'text','text':f'能源消耗量为{i+1} MWh。'} for i in range(4))
    path.write_text(json.dumps(body))


def test_paged_search_exposes_full_total_and_binds_ir_revision(documents,repository):
    add_sources(documents)
    clause=quantitative(repository)
    intent=SearchIntent(target_id=clause.clause_key,contract_digest=clause.clause_digest,data_kind='quantitative',positive_terms=['能源'],limit=2)
    first=documents.search_page('ir-example',intent)
    assert first.total==5 and first.returned==2 and first.next_cursor
    seen={row.object_id for row in first.objects};cursor=first.next_cursor
    while cursor:
        page=documents.search_page('ir-example',intent.model_copy(update={'cursor':cursor}))
        assert page.query_digest==first.query_digest and page.scope['available_pages']==[0]
        assert not seen.intersection(row.object_id for row in page.objects)
        seen.update(row.object_id for row in page.objects);cursor=page.next_cursor
    assert len(seen)==5
    path=documents.resolve('ir-example')/'page.json';body=json.loads(path.read_text());body['blocks'][0]['text']+='修订';path.write_text(json.dumps(body))
    with pytest.raises(ValueError,match='cursor'):
        documents.search_page('ir-example',intent.model_copy(update={'cursor':first.next_cursor}))
