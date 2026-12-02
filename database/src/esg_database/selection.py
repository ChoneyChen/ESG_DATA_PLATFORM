"""Versioned, explicit source selection. Unknown identity always keeps its sources."""
from collections import Counter, defaultdict
from esg_data.hashing import digest
from esg_data.periods import period_label
from .products_contracts import DatasetRequest, DatasetPreview, DatasetDecision, Observation, ObservationPage
from .projection import dated_period, period_coordinate, period_facet
from .comparison import issuer_relation, known_coordinates, measurement_unit


def compile_preview(request: DatasetRequest, source):
    rows = [Observation.model_validate(row) for row in source["observations"]]
    decisions = {row.observation_id: DatasetDecision(observation_id=row.observation_id,
        selected=row.relation in request.policy.relations,
        reason="all_sources" if row.relation in request.policy.relations else "relation_not_selected") for row in rows}
    candidates = [row for row in rows if decisions[row.observation_id].selected]
    if request.policy.mode == "latest_report":
        groups = defaultdict(list)
        for row in candidates:
            if not row.comparison_key:
                decisions[row.observation_id] = decisions[row.observation_id].model_copy(update={"reason": "identity_incomplete_keep_source"})
            else:
                groups[row.comparison_key].append(row)
        for group in groups.values():
            if any(row.source.publication_year is None for row in group):
                for row in group:
                    decisions[row.observation_id] = decisions[row.observation_id].model_copy(update={"reason": "publication_year_unknown_keep_source"})
                continue
            latest = max(row.source.publication_year for row in group)
            tied = sum(row.source.publication_year == latest for row in group) > 1
            for row in group:
                selected = row.source.publication_year == latest
                decisions[row.observation_id] = DatasetDecision(observation_id=row.observation_id, selected=selected,
                    reason=("latest_report_tie_keep_sources" if tied else "latest_report") if selected else "earlier_report_retained_in_database")
    elif request.policy.mode == "prefer_explicit_restated":
        present = {row.observation_id for row in candidates}
        for link in source["links"]:
            if {link["newer_observation_id"], link["older_observation_id"]} <= present:
                old = link["older_observation_id"]
                decisions[old] = DatasetDecision(observation_id=old, selected=False, reason="explicitly_restated:" + link["link_id"])
    selected = [row for row in rows if decisions[row.observation_id].selected]
    title = request.title.strip()
    if not title:
        raise ValueError("Dataset title cannot be blank")
    body = {"schema_version": "capture-dataset-preview-1.0", "title": title,
        "projection_ids": sorted(row["projection_id"] for row in source["projections"]),
        "projection_digests": {row["projection_id"]: row["content_digest"] for row in source["projections"]},
        "policy": request.policy.model_dump(mode="json"), "total": len(rows), "selected": len(selected),
        "periods": dict(sorted(Counter(period_facet(row.period) for row in selected).items())),
        "decisions": [decisions[key].model_dump(mode="json") for key in sorted(decisions)],
        "restatement_link_ids": sorted(row["link_id"] for row in source["links"])}
    return DatasetPreview(**body, preview_digest=digest(body))


def preview_request_digest(request):
    return digest([request.title.strip(), sorted(set(request.projection_ids)), request.policy.model_dump(mode="json")])


def preview_dataset(bridge, request):
    preview = compile_preview(request, bridge.call("product_input", {"projection_ids": request.projection_ids}))
    bridge.call("store_preview", {"preview": preview.model_dump(mode="json"), "request_digest": preview_request_digest(request)})
    return preview


def preview_observations(bridge,request,limit=200,cursor=None):
    return ObservationPage.model_validate(bridge.call("preview_page", {
        "preview_digest": request.preview_digest, "request_digest": preview_request_digest(request),
        "limit": limit, "cursor": cursor}))


def publish_dataset(bridge, request, actor):
    preview = preview_dataset(bridge, request)
    if preview.preview_digest != request.preview_digest:
        raise ValueError("Dataset preview changed; review the current selection before publishing")
    if not preview.selected:
        raise ValueError("The selection contains no observations")
    return bridge.call("publish_dataset", {"preview": preview.model_dump(mode="json"), "actor": actor, "reason": request.reason})


def validate_restatement(new: Observation, old: Observation):
    if new.observation_id == old.observation_id or not new.clause_digest or new.clause_digest != old.clause_digest:
        raise ValueError("A restatement must refer to distinct observations of the same frozen definition")
    if not dated_period(new.period) or not dated_period(old.period) or period_coordinate(new.period) != period_coordinate(old.period):
        raise ValueError("A restatement must identify the same known measurement period")
    if issuer_relation(new, old) != "same":
        raise ValueError("An explicit restatement requires the same identified issuer")
    if new.value.kind != old.value.kind or (new.value.kind == "quantitative" and
            (not measurement_unit(new) or measurement_unit(new) != measurement_unit(old))):
        raise ValueError("An explicit restatement requires compatible measurement units")
    a, b = known_coordinates(new), known_coordinates(old)
    for axis in sorted((a.keys() & b.keys()) - {"reporting_period"}):
        if axis == "value_role" and {str(a[axis]), str(b[axis])} <= {"restated", "actual"}:
            continue
        if a[axis] != b[axis]:
            raise ValueError("Conflicting known identity cannot be a replacement: " + axis)


def record_restatement(bridge, request, actor):
    rows = bridge.call("restatement_input", request.model_dump())
    new, old = (Observation.model_validate(rows[key]) for key in ("newer", "older"))
    validate_restatement(new, old)
    return bridge.call("record_restatement", {**request.model_dump(), "actor": actor, "expected_records": rows})
