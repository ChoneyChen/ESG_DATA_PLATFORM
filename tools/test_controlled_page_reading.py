"""Exercise the controlled reading arms without credentials, network or inference."""

from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from pypdf import PdfWriter
import pytest

import controlled_page_reading as study


@pytest.fixture
def fixture(tmp_path):
    name = "example"
    p = tmp_path / "experiment-inputs" / name
    p.mkdir(parents=True)
    (tmp_path / "holdout").mkdir()
    pdf = tmp_path / "holdout" / "example.pdf"
    writer = PdfWriter()
    for _ in range(2):
        writer.add_blank_page(160, 240)
    writer.write(pdf)
    sha = study.file_digest(pdf)
    key = "E3-4_02"
    clause = study.ClauseRepository(study.ROOT / "ClauseESG/clauses").get(key)
    study.write(tmp_path / "clause.json", clause.model_dump(mode="json"))
    study.write(
        p / "source.json",
        dict(
            document_id="pdf-" + sha[:24],
            ir_run_id="pdf-" + sha,
            ir_revision=1,
            content_digest=sha,
            source_sha256=sha,
            source_kind="pdf",
        ),
    )
    study.write(
        p / "pages.json",
        [
            {"page_index": n, "text": t}
            for n, t in enumerate(
                (
                    "Annual review",
                    "Water consumption in areas with water stress\n2023 2024\nTotal 120 100",
                )
            )
        ],
    )
    study.write(
        p / "freeze.json",
        dict(
            source_sha256=sha,
            native_sha256=study.file_digest(p / "pages.json"),
            source_reference_sha256=study.file_digest(p / "source.json"),
            images={},
        ),
    )
    study.write(
        tmp_path / "example-frozen.json",
        dict(
            source_sha256=sha,
            clause_digest=clause.clause_digest,
            budget=dict(
                max_objects_per_clause=1,
                max_model_calls=2,
                max_output_tokens=2048,
                timeout_seconds=60,
            ),
            jobs=[[0, [key]]],
            limited=[key],
            pdf_pages=2,
            oracle_page=2,
        ),
    )
    study.write(
        tmp_path / "example-reference.json",
        dict(source_sha256=sha, reviewed_pages=[{"clause": key, "page": 2}], facts=[]),
    )

    def args(arm, **changes):
        base = dict(
            mode="simulate",
            fixture=tmp_path,
            report=name,
            clause=tmp_path / "clause.json",
            arm=arm,
            output=tmp_path / arm,
            provider="deepseek",
            model="deepseek-flash",
            max_calls=None,
            timeout=None,
            simulated_status=200,
            simulated_replies=None,
            first_body_sha256=None,
            control=None,
        )
        return Namespace(**(base | changes))

    return args


def test_input_modality_and_replay(fixture):
    with patch.object(
        study.runtime,
        "model_for",
        side_effect=AssertionError("unexpected credential lookup"),
    ):
        text = study.run(fixture("candidate-text"))
        visual = study.run(fixture("candidate-vision"))
        correct = study.run(fixture("oracle-text"))
    a, b = text["calls"][0], visual["calls"][0]
    assert a["prompt_text_sha256"] == b["prompt_text_sha256"]
    assert a["image_sha256"] == [] and len(b["image_sha256"]) == 1
    assert (
        text["engine_traces"][0]["page_indices"]
        == visual["engine_traces"][0]["page_indices"]
        == [0]
    )
    assert correct["engine_traces"][0]["page_indices"] == [1]
    assert not any(
        c["real"] for c in text["calls"] + visual["calls"] + correct["calls"]
    )
    assert text["quality_score"] is None
    replay = study.run(
        fixture("rescored", mode="replay", run_dir=Path(text["run_dir"]))
    )
    assert (
        replay["original_mode"] == "simulate"
        and replay["rescored_archive"] == text["simulated_score"]
    )


@pytest.mark.parametrize(
    "status,category",
    [
        (401, "provider_authentication"),
        (402, "provider_balance"),
        (429, "provider_rate_limit"),
    ],
)
def test_cloud_interruptions_are_not_retried(fixture, status, category):
    r = study.run(fixture("oracle-text", simulated_status=status))
    assert (
        r["status"] == "interrupted"
        and r["provider_interruption"]["category"] == category
    )
    assert r["transport_failure"] and r["quality_score"] is None
    assert [c["http_status"] for c in r["calls"]] == [status]


def test_followup_switches_use_same_first_read(fixture):
    annual = {"clause_key": "E3-4_02", "label": "annual probe", "periods": ["2024"]}
    slash = {"clause_key": "E3-4_02", "label": "slash probe", "periods": ["2023"]}
    with (
        patch.object(study.engine, "annual_headers", return_value=[["2023", "2024"]]),
        patch.object(study.engine, "missing_annual_periods", return_value=[annual]),
        patch.object(study.engine, "_missing_slash_rows", return_value=[slash]),
    ):
        primary = study.run(fixture("oracle-vision"))
        annual_only = study.run(fixture("oracle-annual"))
        both = study.run(fixture("oracle-full"))
    assert len(primary["calls"]) == 1
    assert (
        primary["calls"][0]["body_sha256"]
        == annual_only["calls"][0]["body_sha256"]
        == both["calls"][0]["body_sha256"]
    )
    assert [t["phase"] for t in annual_only["engine_traces"]] == [
        "reading",
        "reading_missing_periods",
    ]
    assert (
        len(both["calls"]) == 2
        and annual_only["calls"][1]["body_sha256"] != both["calls"][1]["body_sha256"]
    )
