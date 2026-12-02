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
