"""Real isolated SQL and HTTP boundaries; these fixtures are synthetic, not report accuracy evidence."""
from collections import Counter
import csv
from hashlib import sha256
from pathlib import Path
import io
import json
import os
import shutil
import subprocess
from zipfile import ZipFile
import pytest
from fastapi.testclient import TestClient
from esg_contracts.facts import (SourceFact, QuantitativePayload, QualitativePayload, EvidenceLocation, ReportedField,
    ReportedContext, ClauseMapping, ClauseCoverage)
from esg_contracts.evidence import DocumentReference
from esg_contracts.exports import ExportManifest, ExportFile
from esg_contracts.annotations import property_tables
from esg_reports.contract import ReportResource, Company
from esg_data.hashing import digest
from esg_database.client import DatabaseBridge
from esg_database.api import create_app
from esg_database.ingestion import canonical
from esg_database.projector import ProjectionWorker
from esg_database.projection import TRANSFORM_VERSION, compile_projection, project_export


@pytest.fixture
def system(tmp_path):
    root = Path(__file__).resolve().parents[1]
    env = {key: value for key, value in os.environ.items() if not key.startswith(("PLATESG_", "ESG_DATABASE_"))}
    env.update(ESG_DATABASE_DATA_DIR=str(tmp_path / "capture"), ESG_DATABASE_PROFILE="capture", ESG_DATABASE_MODULE_ROOT=str(root))
    subprocess.run([shutil.which("node"), str(root / "runtime/manage.mjs"), "init", "--profile", "capture"], env=env,
                   capture_output=True, text=True, check=True)
    bridge = DatabaseBridge(env).start()
    try:
        with TestClient(create_app(bridge), client=("127.0.0.1", 50000)) as client:
            yield client, bridge
    finally:
        bridge.close()


def field(value, role="table"):
    text = str(value)
    return ReportedField(state="stated", raw_text=text, value=value,
        evidence=[EvidenceLocation(object_id="context-"+text, object_type="text_block", page_index=0, excerpt=text, role=role)])


def archive(source="source-a", periods=("2023", "2024", "2025"), *, known=False, publication=2026,
            amount="1.530140000000000000001", interpretation="one", two_targets=False, statement=None,
            unit="吨", value_role=None, structure=None, scope_differences=(), disclosures=(), coverage_fields=None):
    pdf_sha = sha256(source.encode()).hexdigest()
    resource = ReportResource(pdf_id=source, asset_id="pdf-"+pdf_sha[:24], sha256=pdf_sha, original_filename="synthetic.pdf",
        company=Company(name="资源企业"), publication_year=publication)
    document = DocumentReference(document_id=source, ir_run_id="ir-"+source, ir_revision=1, content_digest="content", source_sha256=pdf_sha, report_resource=resource)
    keys = ["TEST.amount", "TEST.other"] if two_targets else ["TEST.amount"]
    targets = {}
    for key in keys:
        contract = {"schema_version": "clause-contract-1.3", "clause_key": key, "data_kind": "qualitative" if statement else "quantitative", "labels": {"zh": "合成测试数量"},
            "definition": "Synthetic amount", "value": {"unit_dimension": "mass"},
            "purposes": {"comparison": {"required_axes": ["reporting_entity", "reporting_boundary", "reporting_period"], "require_complete_scopes": True}}}
        targets[key] = {**contract, "clause_digest": digest(contract)}
    facts, links = [], []
    for index, period in enumerate(periods):
        identity = ReportedContext(reporting_period=field(period, "column_header") if period is not None else ReportedField(),
            reporting_entity=field("实际统计主体") if known else ReportedField(),
            reporting_boundary=field("集团合并") if known else ReportedField(),
            value_role=field(value_role) if value_role else ReportedField())
        fact = SourceFact(source_fact_id=source+"-"+interpretation+"-"+str(index), source_anchor_id="anchor-"+str(index),
            document_id=source, ir_run_id=document.ir_run_id, ir_revision=1, interpretation_id=interpretation, report_resource=resource,
            value=QualitativePayload(statement_raw=statement, structure=structure) if statement else QuantitativePayload(value_raw=amount, value_numeric=amount, unit_raw=unit, parse_status="parsed", comparator="exact"),
            source_row_label="实测数量", identity=identity, quality="grounded",
            evidence=[EvidenceLocation(object_id="cell-"+str(index), object_type="cell", page_index=0, excerpt=statement or amount, role="statement" if statement else "value")])
        facts.append(fact.model_dump(mode="json"))
        links.extend(ClauseMapping(clause_key=key, clause_digest=targets[key]["clause_digest"], source_fact_id=fact.source_fact_id,
            match="different" if scope_differences else "match", reason="Synthetic contract test",
            scope_ids=["scope-synthetic"] if known else [], scope_differences=list(scope_differences)).model_dump(mode="json") for key in keys)
    properties, evidence = property_tables(facts)
    members = {"facts": facts, "properties": properties, "evidence": evidence, "relations": links,
        "targets": targets, "coverage": [ClauseCoverage(clause_key=key, clause_digest=targets[key]["clause_digest"],
            state="covered" if facts else "not_found", fact_count=len(facts), disclosure_observations=list(disclosures), **(coverage_fields or {})).model_dump(mode="json") for key in keys],
        "document": document.model_dump(mode="json"), "diagnostics": []}
    content = {role: canonical(body) for role, body in members.items()}
    files = [ExportFile(name=role+".json", role=role, sha256=sha256(data).hexdigest(), bytes=len(data), records=1 if role=="document" else len(members[role])) for role, data in content.items()]
    run = source+"-"+interpretation
    export_id = "export-"+sha256(canonical(["extraction-export-1.1", run, *[f.sha256 for f in sorted(files, key=lambda f:f.role)]])).hexdigest()
    manifest = ExportManifest(schema_version="extraction-export-1.1", authority="facts", export_id=export_id, run_id=run, engine_version="synthetic-test", engine_identity={}, document=document,
        clause_targets={key: body["clause_digest"] for key, body in targets.items()}, execution_state="completed", sealed_at="2026-10-31T00:00:00Z", files=files)
    data = io.BytesIO()
    with ZipFile(data, "w") as zipped:
        zipped.writestr("manifest.json", manifest.model_dump_json())
        for role, body in content.items():zipped.writestr(role+".json", body)
    return export_id, data.getvalue()


def receive(client, bridge, **kwargs):
    export_id, data = archive(**kwargs)
    response = client.post("/v1/ingestion/exports", content=data)
    assert response.status_code == 200, response.text
    receipt = response.json()
    ProjectionWorker(bridge).tick()
    result = client.get(f"/v1/ingestion/exports/{export_id}/projection")
    assert result.status_code == 200 and result.json()["status"] == "completed", result.text
    return receipt, result.json()["projection"]


def preview(client, projections, mode="all_sources"):
    request = {"title": "隔离合成测试", "projection_ids": projections, "policy": {"mode": mode, "relations": ["match"]}}
    response = client.post("/v1/datasets/preview", json=request)
    assert response.status_code == 200, response.text
    return request, response.json()


def publish(client, request, decision):
    response = client.post("/v1/datasets", json={**request, "preview_digest": decision["preview_digest"], "reason": "Isolated synthetic test only"})
    assert response.status_code == 200, response.text
    return response.json()


def test_three_year_sparse_capture_projects_publishes_and_withdraws_without_raw_loss(system):
    client, bridge = system
    receipt, projection = receive(client, bridge)
    assert receipt["accepted_facts"] == 3 and receipt["rejected_facts"] == 0
    assert projection["periods"] == {"2023":1,"2024":1,"2025":1}
    again = client.post(f"/v1/ingestion/exports/{receipt['export_id']}/projection")
    assert again.json()["projection"] == projection
    request, decision = preview(client, [projection["projection_id"]])
    assert decision["selected"] == 3
    dataset = publish(client, request, decision)
    workflow=client.get(f"/v1/ingestion/exports/{receipt['export_id']}/products").json()
    assert workflow['captured_facts']==3
    assert workflow['projection']['status']=='completed' and workflow['published_dataset_count']==1
    assert workflow['datasets']['total']==1 and not workflow['auto_publish']
    path = "/v2/datasets/"+dataset["dataset_version_id"]
    assert client.get(path).json()["observations"] == 3
    page = client.get(path+"/observations").json()
    assert page["total"] == page["returned"] == 3
    assert {row["period"]["year"] for row in page["items"]} == {2023,2024,2025}
    assert all(row["value"]["value_numeric"] == "1.530140000000000000001" for row in page["items"])
    assert all(not row["comparison"]["eligible"] for row in page["items"])
    assert client.get(path+"/observations?period=2023").json()["total"] == 1
    withdrawal = client.post("/v1/datasets/"+dataset["dataset_version_id"]+"/withdraw", json={"expected_revision":1,"reason":"Synthetic verification finished"})
    assert withdrawal.status_code == 200 and withdrawal.json()["revision"] == 2
    assert client.get(path).status_code == client.get(path+"/observations").status_code == 404
    assert publish(client, request, decision)["state"] == "withdrawn"
    assert client.get(f"/v1/ingestion/exports/{receipt['export_id']}/products").json()['published_dataset_count']==0
    assert client.get(f"/v1/ingestion/exports/{receipt['export_id']}/facts").json()["total"] == 3


def test_unknown_period_and_duplicate_physical_interpretations_remain_visible(system):
    client, bridge = system
    receipt, projection = receive(client, bridge, periods=(None,), two_targets=True)
    assert projection["facts"] == 1 and projection["observations"] == 2 and projection["repeated_occurrences"] == 1
    rows = client.get("/v1/projections/"+projection["projection_id"]+"/observations").json()["items"]
    assert {row["period"]["kind"] for row in rows} == {"unknown"}
    assert len({row["occurrence_id"] for row in rows}) == 1
    assert len({row["observation_id"] for row in rows}) == 2
    request, decision = preview(client, [projection["projection_id"]], "latest_report")
    assert decision["selected"] == 2
    assert {row["reason"] for row in decision["decisions"]} == {"identity_incomplete_keep_source"}


def test_latest_report_and_explicit_restated_policy_are_versioned_and_do_not_overwrite(system):
    client, bridge = system
    _, old = receive(client, bridge, source="older", known=True, publication=2025, periods=("2023",), amount="100")
    _, new = receive(client, bridge, source="newer", known=True, publication=2026,
        periods=("01/01/2023-31/12/2023",), amount="110000", unit="kg")
    ids = [old["projection_id"],new["projection_id"]]
    request, all_sources = preview(client, ids)
    frozen = publish(client, request, all_sources)
    assert frozen["observations"] == 2
    _, latest = preview(client, ids, "latest_report")
    assert latest["selected"] == 1
    records = bridge.call("product_input", {"projection_ids":ids})["observations"]
    by_source = {row["source"]["document_id"]:row for row in records}
    assert by_source["newer"]["period"]["start"] == "2023-01-01"
    assert next(row for row in latest["decisions"] if row["selected"])["observation_id"] == by_source["newer"]["observation_id"]
    response = client.get("/v1/research/comparisons", params={
        "left_observation_id":by_source["older"]["observation_id"],"right_observation_id":by_source["newer"]["observation_id"],
        "design":"cross_company"})
    assert response.status_code==200, response.text
    assert not response.json()["comparable"] and "different_issuers_unconfirmed" in response.json()["reasons"]
    request, previous = preview(client, ids, "prefer_explicit_restated")
    link = {"newer_observation_id":by_source["newer"]["observation_id"],"older_observation_id":by_source["older"]["observation_id"],"reason":"Reviewed synthetic correction"}
    reversed_link = {"newer_observation_id":link["older_observation_id"],"older_observation_id":link["newer_observation_id"],"reason":"Earlier publication claimed as correction"}
    reversed_response = client.post("/v1/restatements", json=reversed_link)
    assert reversed_response.status_code == 422
    assert reversed_response.json()["detail"] == "restatement_publication_order_conflict"
    assert preview(client, ids, "prefer_explicit_restated")[1] == previous
    response = client.post("/v1/restatements", json=link)
    assert response.status_code == 200, response.text
    retry = client.post("/v1/restatements", json={**link, "reason":"Changed on retry"})
    assert retry.status_code == 200 and retry.json() == response.json()
    stale = client.post("/v1/datasets", json={**request,"preview_digest":previous["preview_digest"],"reason":"stale preview"})
    assert stale.status_code == 409
    _, revised = preview(client, ids, "prefer_explicit_restated")
    assert revised["selected"] == 1
    assert client.get("/v2/datasets/"+frozen["dataset_version_id"]+"/observations").json()["total"] == 2
    cycle = client.post("/v1/restatements", json=reversed_link)
    assert cycle.status_code == 409 and cycle.json()["detail"] == "restatement_cycle"


@pytest.mark.parametrize(("new_year", "old_year"), [(2025, 2025), (None, 2025), (2025, None)])
def test_explicit_restatement_when_publication_order_is_unknown(system, new_year, old_year):
    client, bridge = system
    ids = []
    for source, year in (("correction", new_year), ("original", old_year)):
        _, projection = receive(client, bridge, source=source, known=True, publication=year, periods=("2023",))
        records = client.get(f"/v1/projections/{projection['projection_id']}/observations").json()["items"]
        ids.append(records[0]["observation_id"])
    response = client.post("/v1/restatements", json={
        "newer_observation_id":ids[0], "older_observation_id":ids[1], "reason":"Explicitly reviewed order"})
    assert response.status_code == 200, response.text


def test_study_axes_use_frozen_definition_and_scope_without_promoting_every_optional_field(system):
    from esg_database.comparison import compare_study
    from esg_database.products_contracts import Observation

    client, bridge = system
    _, projection = receive(client, bridge, known=True, periods=("2024",), value_role="actual")
    first = client.get("/v1/projections/"+projection["projection_id"]+"/observations").json()["items"][0]
    defn = {"purposes":{"comparison":{"required_axes":["pollutant"]}}}
    first["identity"]["dimensions"]["pollutant"] = field("COD").model_dump(mode="json")
    first["identity"]["entity_aggregation_role"] = field("group").model_dump(mode="json")
    first["identity"]["reporting_boundary"] = field("Manufacturing, Recycling, and R&D").model_dump(mode="json")
    left = Observation.model_validate(first)
    right = left.model_copy(deep=True).model_dump(mode="json")
    right["observation_id"] = "second"
    right["source"]["report_company"] = "另一发行人"
    right["identity"]["reporting_entity"] = field("另一集团").model_dump(mode="json")
    right["identity"]["dimensions"]["audit_comment"] = field("2019 sample method review").model_dump(mode="json")
    right["value"]["unit_raw"] = "kg"
    def compare(*axes):
        return compare_study(left, Observation.model_validate(right), "cross_company", defn, axes)
    assert compare().comparable and compare().normalized_unit == "tonne"
    right["identity"]["reporting_boundary"] = field("Manufacturing, Recycling and R&D").model_dump(mode="json")
    assert compare().comparable
    right["identity"]["reporting_boundary"] = field("Manufacturing and Recycling").model_dump(mode="json")
    assert "identity_differs:reporting_boundary" in compare().reasons
    right["identity"]["reporting_boundary"] = left.identity.reporting_boundary.model_dump(mode="json")
    right["clause_digest"] = "new-reading-hints"
    old_contract = {**defn,"reading":{"vocabulary":{"unit_terms":["tonne"]}}}
    new_contract = {**defn,"reading":{"vocabulary":{"unit_terms":["tonne"],"annual_read_labels":["printed COD"]}}}
    def compare_definitions():
        return compare_study(left, Observation.model_validate(right), "cross_company", old_contract,
                             right_contract=new_contract)
    assert compare_definitions().comparable
    new_contract["reading"]["vocabulary"]["unit_terms"] = ["concentration"]
    assert "definition_differs" in compare_definitions().reasons
    right["clause_digest"] = left.clause_digest
    assert "identity_unconfirmed:audit_comment" in compare("audit_comment").reasons
    right["identity"]["dimensions"]["pollutant"] = field("NH3-N").model_dump(mode="json")
    assert "identity_differs:pollutant" in compare().reasons
    right["identity"]["denominator"] = field("revenue").model_dump(mode="json")
    right["identity"]["value_role"] = field("target").model_dump(mode="json")
    assert {"identity_unconfirmed:denominator","identity_differs:value_role"} <= set(compare().reasons)
    right["value"]["value_numeric"] = None
    assert "right:quantitative_measurement_unavailable" in compare().reasons


def test_repeated_disclosure_uses_corroborated_row_notes_without_changing_source_identity(system):
    from esg_database.comparison import compare_study
    from esg_database.products_contracts import Observation
    from esg_database.projection import source_measure

    client, bridge = system
    _, projection = receive(client, bridge, known=True, periods=("2023",))
    raw, = client.get(f"/v1/projections/{projection['projection_id']}/observations").json()["items"]
    def row(label, source, dimension):
        return Observation.model_validate({**raw, "observation_id":source, "source_row_label":label,
            "source":{**raw["source"], "pdf_sha256":sha256(source.encode()).hexdigest()},
            "identity":{**raw["identity"], "dimensions":{"pollutant":field(dimension)} if dimension else {}}})

    label = "Other standard air emissions"
    original = row(label, "2024 report", label)
    annotated = row(label+"⁶", "2023 report", label)
    def candidate(left, right):
        return compare_study(left, right, "same_company_disclosure", {}).duplicate_candidate

    assert candidate(original, annotated)
    assert source_measure(original) != source_measure(annotated)
    assert not candidate(original, row(label+"⁶", "2023 report", None))
    assert not candidate(original, row("Other air pollutants", "2023 report", "Other air pollutants"))
    for a, b in (("Nitrogen dioxide NO₂", "Nitrogen dioxide NO"), ("Airborne area cm²", "Airborne area cm")):
        assert not candidate(row(a, "2024 report", b), row(b, "2023 report", b))


def test_missing_historical_coverage_does_not_fabricate_read_completion():
    from esg_database.research import tables
    target = {"clause_key":"A","clause_digest":"digest","source":{"document_id":"legacy"},
              "export_id":"e","projection_id":"p","execution_state":"interrupted"}
    records = [{**target,"coverage":None},
               {**target,"coverage":{"clause_key":"B","clause_digest":"d2","state":"covered","fact_count":1}}]
    absent, legacy = tables([],coverage=records)["coverage"]
    assert absent["record_kind"] == "clause_summary" and absent["reading_completion"] == "unknown"
    assert not absent.get("coverage_state") and "fact_count" not in absent
    assert legacy["fact_count"] == 1 and legacy["reading_completion"] == "unknown"
    assert legacy["reasons"] is None and legacy["covered_scopes"] is None


def test_projection_finds_its_scope_using_frozen_coordinates(system):
    client, bridge = system
    receipt, _ = receive(client, bridge, known=True, periods=("2023",))
    payload = bridge.call("projection_input", {"export_id": receipt["export_id"]})
    contract = payload["targets"][0]["contract"]
    contract["output_scopes"] = [{"scope_id": "annual-location", "period": "annual", "method": "location_based"}]
    contract["purposes"]["comparison"]["required_axes"].append("measurement_method")
    identity = payload["facts"][0]["record"]["identity"]
    identity["measurement_method"] = field("location_based").model_dump(mode="json")
    mapping = payload["relations"][0]["mapping"]
    mapping["scope_ids"] = []
    observation, = compile_projection(payload)["observations"]
    assert observation["comparison"]["eligible"]
    assert not observation["mapping"]["scope_ids"]

    identity["measurement_method"] = field("market_based").model_dump(mode="json")
    mapping["scope_ids"] = ["annual-location"]
    observation, = compile_projection(payload)["observations"]
    assert observation["comparison"]["reasons"] == ["applicable_scope_unconfirmed"]


def test_projection_upgrade_keeps_existing_snapshot(system, monkeypatch):
    from esg_database import projection as compiler

    client, bridge = system
    export_id, data = archive()
    assert client.post("/v1/ingestion/exports", content=data).status_code == 200
    with monkeypatch.context() as patch:
        patch.setattr(compiler, "TRANSFORM_VERSION", "capture-observation-1.1")
        previous = project_export(bridge, export_id)
    ProjectionWorker(bridge).tick()
    path = f"/v1/ingestion/exports/{export_id}/projection"
    assert client.get(path).json()["projection"] == previous
    assert client.post(path).json()["projection"] == previous
    assert client.get("/v1/projections").json()["total"] == 1


def test_research_recovers_exact_split_magnitudes_keeps_captured_fields(system):
    from esg_database.research import tables

    client, bridge = system
    _, projection = receive(client, bridge, known=True, periods=("2023",))
    observations = bridge.call("product_input", {"projection_ids": [projection["projection_id"]]})["observations"]
    observations[0]["value"].update(value_raw="more than 7.5 million", unit_raw="kilowatt hours (kWh)",
        parse_status="unparsed", comparator="unknown", value_numeric=None)
    result = tables(observations)
    raw, = result["facts"]
    analytical, = result["quantitative"]
    assert (raw["value_raw"], raw["unit_raw"], raw["parse_status"]) == (
        "more than 7.5 million", "kilowatt hours (kWh)", "unparsed")
    assert (analytical["unit_id"], analytical["comparator"], analytical["value_lower"]) == (
        "megajoule", "greater_than", "27000000")


def test_public_snapshot_paginates_beyond_one_thousand_without_duplicate_or_loss(system):
    client, bridge = system
    _, projection = receive(client, bridge, periods=tuple("2023" for _ in range(1205)))
    request, decision = preview(client, [projection["projection_id"]])
    dataset = publish(client, request, decision)
    path = "/v2/datasets/"+dataset["dataset_version_id"]+"/observations"
    cursor, seen, pages = None, [], 0
    while True:
        response = client.get(path, params={"limit":200,**({"cursor":cursor} if cursor else {})})
        assert response.status_code == 200, response.text
        page = response.json();pages += 1
        assert page["total"] == 1205
        seen.extend(row["observation_id"] for row in page["items"])
        cursor = page["next_cursor"]
        if not cursor:break
        assert client.get(path,params={"limit":100,"cursor":cursor}).status_code == 422
    assert pages == 7 and len(seen) == len(set(seen)) == 1205


def test_research_csv_and_parquet_have_exact_decimals_typed_years_and_frozen_definitions(system):
    from decimal import Decimal
    import pyarrow as pa
    import pyarrow.parquet as pq
    client, bridge = system
    differences = [{"axis":"denominator","reported":"revenue","expected":"net_revenue","raw_text":"Revenue"}]
    _, projection = receive(client, bridge, unit="thousands m³", value_role="target", scope_differences=differences)
    base="/v1/projections/"+projection["projection_id"]
    result=client.get(base+"/export?format=csv")
    assert result.status_code==200,result.text
    with ZipFile(io.BytesIO(result.content)) as zipped:
        manifest=json.loads(zipped.read("manifest.json"))
        assert manifest["schema_version"]=="capture-research-1.3"
        assert manifest["complete"] and manifest["observations"]==3 and not manifest["aggregation_performed"]
        rows=list(csv.DictReader(io.StringIO(zipped.read("facts.csv").decode())))
        assert {row["year"] for row in rows}=={"2023","2024","2025"}
        assert {row["value_numeric"] for row in rows}=={"1.530140000000000000001"}
        assert {row["unit_raw"] for row in rows}=={"thousands m³"}
        normalized=list(csv.DictReader(io.StringIO(zipped.read("quantitative.csv").decode())))
        assert {row["observation_id"] for row in normalized}=={row["observation_id"] for row in rows}
        assert {row["value_numeric"] for row in normalized}=={"1530.140000000000000001"}
        assert {row["unit_id"] for row in normalized}=={"cubic-metre"}
        assert {row["value_role"] for row in normalized}=={"target"}
        assert json.loads(zipped.read("definitions.json"))[0]["clause_key"]=="TEST.amount"
        properties=list(csv.DictReader(io.StringIO(zipped.read("properties.csv").decode())))
        assert all(row["value_type"] not in {"object","array"} for row in properties)
        assert {row["value_text"] for row in properties if row["field_key"]=="scope_differences"
            and row["value_path"]=="/0/raw_text"}=={"Revenue"}
        relations=list(csv.DictReader(io.StringIO(zipped.read("relations.csv").decode())))
        assert {row["reason"] for row in relations}=={"Synthetic contract test"}
    result=client.get(base+"/export?format=parquet")
    assert result.status_code==200,result.text
    with ZipFile(io.BytesIO(result.content)) as zipped:
        table=pq.read_table(io.BytesIO(zipped.read("facts.parquet")))
        assert pa.types.is_decimal(table.schema.field("value_numeric").type)
        assert pa.types.is_integer(table.schema.field("year").type)
        assert pa.types.is_date32(table.schema.field("period_start").type)
        assert set(table.column("value_numeric").to_pylist())=={Decimal("1.530140000000000000001")}
        normalized=pq.read_table(io.BytesIO(zipped.read("quantitative.parquet")))
        assert set(normalized.column("value_numeric").to_pylist())=={Decimal("1530.140000000000000001")}
        relations=pq.read_table(io.BytesIO(zipped.read("relations.parquet")))
        assert pa.types.is_boolean(relations.schema.field("comparison_eligible").type)
    too_precise="0."+"1"*80
    _, huge = receive(client, bridge, source="wide-precision",periods=("2023",),amount=too_precise)
    assert client.get("/v1/projections/"+huge["projection_id"]+"/export?format=csv").status_code==200
    assert client.get("/v1/projections/"+huge["projection_id"]+"/export?format=parquet").status_code==413


def test_qualitative_projection_preserves_unknown_period_and_literal_statement(system):
    client, bridge = system
    statement="2023年至2025年持续实施环境监测；未声明具体统计边界。"
    structure={"topic":"环境监测","action":"持续实施环境监测"}
    _, projection=receive(client,bridge,source="statement",periods=(None,),statement=statement,structure=structure)
    base="/v1/projections/"+projection["projection_id"]
    rows=client.get(base+"/observations").json()["items"]
    assert len(rows)==1 and rows[0]["value"]["kind"]=="assertion"
    assert rows[0]["value"]["statement_raw"]==statement and rows[0]["period"]["kind"]=="unknown"
    with ZipFile(io.BytesIO(client.get(base+"/export").content)) as zipped:
        facts=list(csv.DictReader(io.StringIO(zipped.read("facts.csv").decode())))
        qualitative=list(csv.DictReader(io.StringIO(zipped.read("qualitative.csv").decode())))
        assert facts[0]["statement_raw"]==statement
        assert qualitative==[{"observation_id":facts[0]["observation_id"],**structure,"subject":""}]


def test_coverage_export_carries_zero_fact_disclosure_and_respects_published_members(system):
    client, bridge = system
    selected={"state":"not_applicable","statement_raw":"Not applicable to Northern division",
              "period_raw":"2024","page_index":4,"source_row_label":"Northern division","source_row_page_index":3,
              "source_row_id":"row-10","source_column_id":"FY24"}
    unselected={"state":"not_disclosed","statement_raw":"This metric was not disclosed",
                "period_raw":"2023","page_index":5}
    separate={"state":"not_available","statement_raw":"Data unavailable","period_raw":"2024","page_index":9}
    _, report=receive(client,bridge,source="public-member",periods=("2024",),disclosures=(selected,unselected),
                     coverage_fields={"reasons":["object_budget_exhausted","document_read_failed"],
                                      "required_scopes":["group","site"],"covered_scopes":["site"],
                                      "candidate_objects":2,"inspected_objects":1})
    receipt, zero=receive(client,bridge,source="no-public-member",periods=(),disclosures=(separate,))
    assert receipt["accepted_facts"]==0

    def download(path, **filters):
        response=client.get(path,params=filters)
        assert response.status_code==200,response.text
        with ZipFile(io.BytesIO(response.content)) as zipped:
            coverage=list(csv.DictReader(io.StringIO(zipped.read("coverage.csv").decode())))
            sources=list(csv.DictReader(io.StringIO(zipped.read("sources.csv").decode())))
            definitions=json.loads(zipped.read("definitions.json"))
            manifest=json.loads(zipped.read("manifest.json"))
        return coverage,sources,definitions,manifest

    partial = "/v1/projections/"+report["projection_id"]+"/export"
    rows, _, _, _ = download(partial)
    summary, = (r for r in rows if r["record_kind"] == "clause_summary")
    assert (summary["coverage_state"], summary["fact_count"], summary["reading_completion"]) == ("covered", "1", "incomplete")
    assert json.loads(summary["required_scopes"]) == ["group","site"]
    assert json.loads(summary["covered_scopes"]) == ["site"]
    assert json.loads(summary["reasons"]) == ["object_budget_exhausted","document_read_failed"]
    assert summary["execution_state"] == "completed" and len(rows)==3
    internal="/v1/projections/"+zero["projection_id"]+"/export"
    coverage,sources,definitions,manifest=download(internal)
    assert manifest["observations"]==0
    assert [item["coverage_state"] for item in coverage]==["not_found",""]
    assert [item["disclosure_state"] for item in coverage]==["","not_available"]
    assert coverage[1]["statement_raw"]==separate["statement_raw"]
    assert coverage[1]["source_id"]==sources[0]["source_id"]
    assert coverage[1]["clause_digest"]==definitions[0]["clause_digest"]
    assert download(internal,period="2023")[0]==[]
    assert len(download(internal,period="2024",clause_key="TEST.amount")[0])==1

    request,decision=preview(client,[report["projection_id"],zero["projection_id"]])
    dataset=publish(client,request,decision)
    public="/v2/datasets/"+dataset["dataset_version_id"]+"/export"
    coverage,sources,_,_=download(public)
    assert [item["statement_raw"] for item in coverage]==[selected["statement_raw"]]
    assert coverage[0]["coverage_state"]=="" and coverage[0]["page_index"]=="4"
    assert (coverage[0]["source_row_page_index"],coverage[0]["source_row_id"],coverage[0]["source_column_id"])==("3","row-10","FY24")
    assert coverage[0]["record_kind"]=="disclosure" and not coverage[0]["required_scopes"] and not coverage[0]["execution_state"]
    assert [item["pdf_id"] for item in sources]==["public-member"]
    assert download(public,period="2023")[0]==[]
    assert download(public,clause_key="TEST.unselected")[0]==[]
    dataset_id=dataset["dataset_version_id"]
    withdrawn=client.post(f"/v1/datasets/{dataset_id}/withdraw",json={"expected_revision":dataset["revision"],"reason":"Isolated visibility test"})
    assert withdrawn.status_code==200,withdrawn.text
    assert client.get(public).status_code==404
    historical=f"/v1/datasets/{dataset_id}/export"
    assert download(historical)[0]==coverage
    assert download(historical,period="2023")[0]==[]


def test_projection_failure_does_not_change_receipt_and_can_be_retried(system,monkeypatch):
    client, bridge = system
    export_id,data=archive()
    receipt=client.post("/v1/ingestion/exports",content=data).json()
    import esg_database.projector as module
    original=module.project_export
    def unavailable(*args):raise ValueError("Simulated projection defect")
    monkeypatch.setattr(module,"project_export",unavailable)
    ProjectionWorker(bridge).tick()
    status=client.get(f"/v1/ingestion/exports/{export_id}/projection").json()
    assert status["status"]=="failed" and not status["retryable"]
    assert client.get(f"/v1/ingestion/receipts/{export_id}").json()==receipt
    monkeypatch.setattr(module,"project_export",original)
    assert client.post(f"/v1/ingestion/exports/{export_id}/projection").json()["status"]=="completed"
