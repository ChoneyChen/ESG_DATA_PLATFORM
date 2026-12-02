"""Run or rescore one controlled PDF-reading arm using the product extraction pipeline."""

import argparse
from base64 import b64decode
from contextlib import ExitStack
from hashlib import file_digest as stream_digest, sha256
import json
from pathlib import Path
import sys
import time
from unittest.mock import patch

import httpx
from esg_clauses.descriptor import parse_record
from esg_clauses.repository import ClauseRepository
from esg_contracts.evidence import DocumentReference, PDFPageText
from esg_contracts.facts import RunRequest
from esg_contracts.model_providers import ModelSelection
from esg_extraction.models.errors import ModelRunFailure
from esg_extraction.pipeline import engine, runtime
from esg_extraction.pipeline.adapters import chat_completion_model
from esg_extraction.pipeline.adapters.artifacts import FileArtifactPort
from esg_extraction.pipeline.adapters.deepseek_model import DeepSeekModel
from esg_extraction.pipeline.state import RunStore
from esg_runtime.execution_slot import ExecutionSlot

sys.path.insert(0, str(Path(__file__).resolve().parent))
from score_page_reading import score


# Page assignment, image input, and additional reading are independent experiment factors.
ARMS = {
    "candidate-text": ("candidate", False, "off"),
    "candidate-vision": ("candidate", True, "off"),
    "oracle-text": ("oracle", False, "off"),
    "oracle-vision": ("oracle", True, "off"),
    "oracle-annual": ("oracle", True, "annual"),
    "oracle-full": ("oracle", True, "all"),
    "native-primary": ("native", True, "off"),
    "full": ("native", True, "all"),
}
ROOT = Path(__file__).resolve().parents[1]


def read(path):
    return json.loads(path.read_bytes())


def write(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    )
    tmp.replace(path)


def digest(data):
    return sha256(data).hexdigest()


def file_digest(path):
    with path.open("rb") as file:
        return stream_digest(file, "sha256").hexdigest()


class FrozenDocument:
    """Original PDF, complete native text catalog and frozen page images from a study fixture."""

    def __init__(self, args):
        directory = args.fixture / "experiment-inputs" / args.report
        self.directory = directory
        self.plan = read(args.fixture / f"{args.report}-frozen.json")
        self.checks = read(directory / "freeze.json")
        self.reference = read(args.fixture / f"{args.report}-reference.json")
        self.clause = parse_record(read(args.clause))
        self.pdf_path = args.fixture / "holdout" / f"{args.report}.pdf"
        self.document = DocumentReference.model_validate(
            read(directory / "source.json")
        )
        self.asset = "pdf-" + self.document.source_sha256[:24]
        self.catalog = [
            PDFPageText.model_validate(row) for row in read(directory / "pages.json")
        ]
        if not (
            file_digest(self.pdf_path)
            == self.plan["source_sha256"]
            == self.document.source_sha256
            == self.checks["source_sha256"]
            == self.reference["source_sha256"]
        ):
            raise ValueError(
                "Original PDF, reference and frozen source identity differ"
            )
        if (
            file_digest(directory / "pages.json") != self.checks["native_sha256"]
            or file_digest(directory / "source.json")
            != self.checks["source_reference_sha256"]
            or self.clause.clause_digest != self.plan["clause_digest"]
        ):
            raise ValueError("Frozen native input or clause has changed")
        if [p.page_index for p in self.catalog] != list(range(self.plan["pdf_pages"])):
            raise ValueError("Incomplete original-page catalog")
        key = self.clause.clause_key
        if not all(
            0 <= index < len(self.catalog) and keys == [key]
            for index, keys in self.plan["jobs"]
        ):
            raise ValueError("Frozen page assignment differs from the selected clause")
        if {"clause": key, "page": self.plan["oracle_page"]} not in self.reference[
            "reviewed_pages"
        ]:
            raise ValueError("Oracle page is outside the reviewed reference")
        self.page_client = None

    def pdf(self, asset):
        if asset != self.asset:
            raise ValueError("Unexpected PDF")
        return self.document

    def pages(self, asset):
        self.pdf(asset)
        return self.catalog

    def image(self, asset, index, *, thumbnail=False):
        self.pdf(asset)
        name = f"{index}-{'thumb' if thumbnail else 'full'}.bin"
        expected = self.checks["images"].get(name)
        if expected:
            data = (self.directory / "images" / name).read_bytes()
            if digest(data) != expected:
                raise ValueError("Frozen PDF page image has changed")
            return data
        # The current native ranker can select another original page. Use the product renderer.
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from esg_document.api.reading_pages import reading_pages_router

        if self.page_client is None:
            app = FastAPI()
            pdf_path, original = self.pdf_path, self.document.source_sha256

            class Assets:
                def get(self, _):
                    return {"sha256": original}

                def resolve(self, _):
                    return pdf_path

            app.include_router(reading_pages_router(Assets(), None))
            self.page_client = TestClient(app)
        result = self.page_client.get(
            f"/api/report-assets/{asset}/reading-pages/{index}/image",
            params={"thumbnail": thumbnail},
        )
        result.raise_for_status()
        return result.content


def frozen_score(source, run_dir):
    bundle = read(run_dir / "results/facts.json")
    traces = [
        read(file) for file in sorted((run_dir / "diagnostics/calls").glob("*.json"))
    ]
    if (
        bundle["clause_targets"].get(source.clause.clause_key)
        != source.clause.clause_digest
    ):
        raise ValueError("Archived results belong to another clause revision")
    return score(source.reference, bundle, traces), traces


def replay(source, directory):
    result, traces = frozen_score(source, directory)
    bundle = read(directory / "results/facts.json")
    protocol = directory.parents[1] / "protocol.json"
    original_mode = read(protocol)["mode"] if protocol.is_file() else "archived"
    return {
        "mode": "replay",
        "source_run": str(directory),
        "original_mode": original_mode,
        "engine": bundle.get("engine_identity"),
        "source_sha256": source.document.source_sha256,
        "clause_digest": source.clause.clause_digest,
        "rescored_archive": result,
        "traces": [
            {k: t.get(k) for k in ("phase", "page_indices", "image_digests", "status")}
            for t in traces
        ],
    }


def protocol(args, source):
    assignment, images, repair = ARMS[args.arm]
    budget = {**source.plan["budget"]}
    if args.max_calls is not None:
        budget["max_model_calls"] = args.max_calls
    if args.timeout is not None:
        budget["timeout_seconds"] = args.timeout
    selection = ModelSelection(provider=args.provider, model=args.model)
    request = RunRequest(
        asset_id=source.asset,
        clause_keys=[source.clause.clause_key],
        budget=budget,
        name=f"Controlled page reading ({args.arm})",
        model_selection=selection,
    )
    plan = (
        list(source.plan["jobs"])
        if assignment == "candidate"
        else [[source.plan["oracle_page"] - 1, [source.clause.clause_key]]]
    )
    if assignment != "native" and len(plan) > request.budget.max_objects_per_clause:
        raise ValueError("Assigned pages exceed frozen page budget")
    spec = {
        "mode": args.mode,
        "arm": args.arm,
        "report": args.report,
        "source_sha256": source.document.source_sha256,
        "native_sha256": source.checks["native_sha256"],
        "reference_sha256": file_digest(args.fixture / f"{args.report}-reference.json"),
        "clause_key": source.clause.clause_key,
        "clause_digest": source.clause.clause_digest,
        "engine": engine.ENGINE_VERSION,
        "fingerprint": runtime.engine_digest(),
        "provider": selection.provider,
        "model": selection.model,
        "budget": request.budget.model_dump(),
        "page_assignment": assignment,
        "assigned_pages": [n + 1 for n, _ in plan] if assignment != "native" else None,
        "images": images,
        "followup": repair,
    }
    return request, plan, spec


def error_chain(error):
    chain = []
    while error is not None and len(chain) < 8:
        item = {"type": type(error).__name__}
        if type(getattr(error, "errno", None)) is int:
            item["errno"] = error.errno
        chain.append(item)
        error = error.__cause__ or error.__context__
    return chain


class StudyTransport:
    """Record sanitized request metadata and keep the real transport inaccessible to simulated runs."""

    def __init__(self, args, images, budget):
        self.args = args
        self.images = images
        self.budget = budget
        self.calls = []
        self.failed = False
        self.original_send = httpx.AsyncClient.send
        self.replies = read(args.simulated_replies) if args.simulated_replies else []

    def request_metadata(self, request):
        # Only observe model input, never request headers or provider response content.
        payload = json.loads(request.content)
        content = payload["messages"][0]["content"]
        parts = content if isinstance(content, list) else []
        visual = [
            digest(b64decode(part["image_url"]["url"].split(",", 1)[1]))
            for part in parts
            if part["type"] == "image_url"
        ]
        text = (
            next((part["text"] for part in parts if part["type"] == "text"), None)
            if parts
            else content
        )
        if (
            not self.calls
            and self.args.first_body_sha256
            and digest(request.content) != self.args.first_body_sha256
        ):
            raise RuntimeError(
                "First request differs from the verified offline preview"
            )
        if (
            payload["model"] != self.args.model
            or bool(visual) != self.images
            or not isinstance(text, str)
        ):
            raise ValueError("Request does not match the selected reading arm")
        return {
            "body_bytes": len(request.content),
            "body_sha256": digest(request.content),
            "prompt_text_sha256": digest(text.encode()),
            "image_sha256": visual,
            "model": payload["model"],
            "http_status": None,
            "real": self.args.mode == "cloud",
        }

    def simulate(self, request):
        position = len(self.calls) - 1
        decision = (
            self.replies[position] if position < len(self.replies) else {"items": []}
        )
        choice = {"finish_reason": "stop", "message": {"content": json.dumps(decision)}}
        status = self.args.simulated_status
        return httpx.Response(
            status,
            json={"choices": [choice]},
            request=request,
            headers={"Retry-After": "0"} if status == 429 else {},
        )

    async def send(self, client, request, *pos, **kwargs):
        if (
            self.failed
            or len(self.calls) >= self.budget
            or request.method != "POST"
            or str(request.url) != DeepSeekModel.endpoint
        ):
            raise RuntimeError("Study transport stopped before another request")
        entry = self.request_metadata(request)
        self.calls.append(entry)
        write(self.args.output / "transport.json", self.calls)
        started = time.monotonic()
        try:
            if self.args.mode == "simulate":
                response = self.simulate(request)
            else:
                stages = []

                async def trace_phase(event, _info):
                    if event.startswith(
                        ("connection.", "http11.", "http2.")
                    ) and event.endswith((".complete", ".failed")):
                        stages.append(event)

                entry["transport_phases"] = stages
                request.extensions["trace"] = trace_phase
                response = await self.original_send(client, request, *pos, **kwargs)
            entry["http_status"] = response.status_code
            self.failed = not response.is_success
            return response
        except httpx.RequestError as exc:
            self.failed = True
            entry["exception_chain"] = error_chain(exc)
            raise
        finally:
            entry["elapsed_seconds"] = round(time.monotonic() - started, 3)
            write(self.args.output / "transport.json", self.calls)


class ArmReader:
    """Select the engine input modality while preserving the model's actual capabilities."""

    def __init__(self, adapter, transport):
        self.adapter = adapter
        self.transport = transport
        self.accepts_images = transport.images
        self.provider_name = adapter.provider_name
        self.progress_callback = None

    def complete(self, **kwargs):
        self.adapter.progress_callback = self.progress_callback
        try:
            return self.adapter.complete(**kwargs)
        except ModelRunFailure as exc:
            # A stream can fail after the HTTP server has accepted the request.
            if exc.category.startswith("provider_"):
                self.transport.failed = True
            raise

    def close(self):
        self.adapter.close()


def configure_arm(stack, spec, plan, source, transport, selection):
    normal_model_for = runtime.model_for

    def arm_model(choice, store):
        if choice != selection:
            raise ValueError("Unexpected model in controlled reading arm")
        model = (
            normal_model_for(choice, store)
            if spec["mode"] == "cloud"
            else DeepSeekModel(choice.model, "offline-transport-fixture")
        )
        return ArmReader(model, transport)

    async def send(client, request, *pos, **kwargs):
        return await transport.send(client, request, *pos, **kwargs)

    stack.enter_context(patch.object(runtime, "model_for", side_effect=arm_model))
    stack.enter_context(
        patch.object(chat_completion_model, "_retry_after", return_value=None)
    )
    stack.enter_context(patch.object(httpx.AsyncClient, "send", send))
    if spec["page_assignment"] != "native":
        stack.enter_context(
            patch.object(
                engine, "page_plan", return_value=(plan, source.plan["limited"])
            )
        )
    if spec["followup"] != "all":
        stack.enter_context(
            patch.object(engine, "_missing_slash_rows", return_value=[])
        )
    if spec["followup"] == "off":
        stack.enter_context(
            patch.object(engine, "missing_annual_periods", return_value=[])
        )


def study_result(args, source, artifacts, run_id, state, transport):
    run_dir = artifacts.path(run_id, "results/facts.json").parents[1]
    traces = [read(f) for f in sorted((run_dir / "diagnostics/calls").glob("*.json"))]
    result = {
        "run_id": run_id,
        "run_dir": str(run_dir),
        "mode": args.mode,
        "status": state["status"],
        "quality_score": None,
        "provider_interruption": state.get("provider_interruption"),
        "transport_failure": transport.failed,
        "calls": transport.calls,
        "engine_traces": traces,
    }
    if (run_dir / "results/facts.json").is_file():
        scores, traces = frozen_score(source, run_dir)
        if (
            args.mode == "cloud"
            and not transport.failed
            and transport.calls
            and traces
            and all(t.get("status") == "ok" for t in traces)
        ):
            result["quality_score"] = scores
        elif args.mode == "simulate":
            result["simulated_score"] = scores
    return result


def run(args):
    source = FrozenDocument(args)
    if args.mode == "replay":
        return replay(source, args.run_dir)
    request, plan, spec = protocol(args, source)
    if args.mode == "cloud" and (not args.control or not args.control.is_dir()):
        raise ValueError(
            "Cloud mode requires the configured development control directory"
        )
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    write(out / "protocol.json", spec)
    # Fresh run state sits beside development provider configuration; only product code resolves it.
    store_dir = args.control if args.mode == "cloud" else out / "control"
    store = RunStore(
        store_dir / ("study-" + digest(str(out).encode())[:24] + ".sqlite3")
    )
    repo = ClauseRepository(ROOT / "ClauseESG/clauses")
    artifacts = FileArtifactPort(out / "artifacts")
    transport = StudyTransport(args, spec["images"], request.budget.max_model_calls)
    started = time.monotonic()
    with ExitStack() as stack:
        if args.mode == "cloud":
            slot = ExecutionSlot(args.execution_lock).acquire()
            stack.callback(slot.close)
        stack.enter_context(
            patch.object(
                runtime, "resources", return_value=(repo, store, artifacts, source)
            )
        )
        configure_arm(stack, spec, plan, source, transport, request.model_selection)
        state = store.create(
            request,
            repo.freeze({source.clause.clause_key: source.clause}),
            source.document.model_dump(mode="json"),
            engine_fingerprint=spec["fingerprint"],
        )
        run_id = state["run_id"]
        try:
            result = runtime.execute(run_id)
            while result.get("execution_continues") and not transport.failed:
                result = runtime.execute(run_id)
        finally:
            if source.page_client:
                source.page_client.close()
            actual = store.get(run_id)
            write(
                args.output / "execution.json",
                {
                    "run_id": run_id,
                    "status": actual["status"],
                    "transport_failure": transport.failed,
                    "elapsed_seconds": round(time.monotonic() - started, 3),
                    "local_model_calls": 0,
                    "remote_http_attempts": len(transport.calls)
                    if args.mode == "cloud"
                    else 0,
                },
            )
    return study_result(args, source, artifacts, run_id, actual, transport)


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("simulate", "cloud", "replay"))
    parser.add_argument("--fixture", type=Path, required=True)
    parser.add_argument("--report", required=True, help="Frozen report identifier")
    parser.add_argument(
        "--clause", type=Path, required=True, help="Frozen clause record"
    )
    parser.add_argument("--arm", choices=ARMS)
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="New study directory, or new JSON file for replay",
    )
    parser.add_argument(
        "--run-dir", type=Path, help="Existing result directory for offline rescoring"
    )
    parser.add_argument("--provider", choices=("deepseek",))
    parser.add_argument("--model", choices=("deepseek-flash",))
    parser.add_argument(
        "--control",
        type=Path,
        help="Existing development control directory with product configuration",
    )
    parser.add_argument(
        "--execution-lock",
        type=Path,
        default=ROOT / ".local/data/control/model-execution.lock",
    )
    parser.add_argument(
        "--first-body-sha256",
        help="Require the first JSON body to match a frozen offline preview before sending",
    )
    parser.add_argument("--max-calls", type=int)
    parser.add_argument("--timeout", type=float)
    parser.add_argument(
        "--simulated-replies",
        type=Path,
        help="Optional JSON array of mock decisions, one per simulated transport call",
    )
    parser.add_argument(
        "--simulated-status", type=int, choices=(200, 401, 402, 429, 503), default=200
    )
    args = parser.parse_args()
    if args.mode == "replay" and (not args.run_dir or args.output.exists()):
        parser.error("Replay requires an existing run directory and a new output file")
    if args.mode != "replay" and not all((args.arm, args.provider, args.model)):
        parser.error("Explicitly choose an arm, provider and model")
    if args.mode != "simulate" and (
        args.simulated_status != 200 or args.simulated_replies
    ):
        parser.error("Simulated HTTP status is limited to simulation mode")
    return args


if __name__ == "__main__":
    args = arguments()
    result = run(args)
    target = args.output if args.mode == "replay" else args.output / "result.json"
    write(target, result)
    print(target, result.get("status", result["mode"]))
    if args.mode == "cloud" and result["quality_score"] is None:
        raise SystemExit(1)
