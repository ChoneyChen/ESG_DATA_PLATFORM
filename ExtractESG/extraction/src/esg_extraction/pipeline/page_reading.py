"""Compact native-text hints for reading printed rows and their notes."""

from collections import defaultdict
import re
import unicodedata

from esg_data.literals import parse_number
from esg_data.normalize import fold
from esg_data.units import is_unit_expression


ANNUAL_HEADER = re.compile(r"(?<![\d.,])(?:19|20)\d{2}(?:[ \t]+(?:19|20)\d{2})+(?![\d.,])")
NUMBER = r"[−–-]?(?:\d{1,3}(?:[,，]\d{3})+|\d+)(?:\.\d+)?(?:[ \t]*[%％])?"
CELL = rf"(?:{NUMBER}|N[./]?A|[-–—/／])"
NOTE_MARKER = re.compile(r"(?:\bnotes?\s*|注(?:释)?\s*)(\d{1,2})(?!\d)", re.I)
NOTE_LINE = re.compile(r"^\s*(?:[（(](\d{1,2})[)）]|(?:note\s+|注\s*)(\d{1,2})\s*[:：])\s*(.+)", re.I)
EMPTY_PRINTED = re.compile(r"(?:[-–—－/／]+|n[/.]?a|none|null|无)[.。]?", re.I)
YEAR = re.compile(r"(?<!\d)(?:19|20|21)\d{2}(?!\d)")


def quote_key(text):
    normalized = fold(unicodedata.normalize("NFKC", text))
    return "".join(character for character in normalized if character.isalnum())


def annual_headers(page_text):
    """Return exact year columns in print order, excluding dates and prose ranges."""
    return [list(years) for years in dict.fromkeys(
        tuple(match[0].split()) for match in ANNUAL_HEADER.finditer(page_text)
        if 2 <= len(match[0].split()) <= 8 and len(set(match[0].split())) == len(match[0].split())
    )]


CONTEXT_HEADINGS = {
    "boundary": "reporting_boundary", "reporting boundary": "reporting_boundary", "统计边界": "reporting_boundary",
    "entity": "reporting_entity", "reporting entity": "reporting_entity", "统计主体": "reporting_entity",
    "method": "measurement_method", "方法": "measurement_method",
    "denominator": "denominator", "分母": "denominator",
}


def _source_text(source, role):
    return dict(object_id=source.object_id, object_type=source.object_type, page_index=source.page_index,
                excerpt=source.text, bbox=source.bbox, role=role)


class AnnualPage:
    """Page-local row candidates. A number is never a row identifier."""

    def __init__(self, page_text, frames=(), page_index=0):
        self.lines = page_text.splitlines()
        self.line_keys = [quote_key(line) for line in self.lines]
        self.headers = {}
        self.physical = []
        self.cache = {}
        heading = None
        for i, line in enumerate(self.lines):
            if headers := annual_headers(line):
                heading = (i, headers[0]) if len(headers) == 1 else None
            self.headers[i] = heading
        for frame in frames:
            for row in frame.rows:
                if row.row_role == "header":
                    continue
                printed, evidence = {}, {}
                for cell in row.cells:
                    if cell.page_index != page_index or cell.candidate_kind != "measurement":
                        continue
                    headers = frame.column_sources.get(cell.column_id, [])
                    years = list(dict.fromkeys(y for h in headers for y in YEAR.findall(h.text)))
                    if len(years) != 1 or years[0] in printed:
                        # Repeated same-year columns need a subheader or distinct series.
                        if len(years) == 1 and years[0] in printed:
                            printed = {}
                            break
                        continue
                    year = years[0]
                    printed[year] = cell.raw_text
                    evidence[year] = [dict(object_type="cell", object_id=cell.source_object_id or cell.cell_id,
                        row_id=row.row_id, column_id=cell.column_id, page_index=page_index, excerpt=cell.raw_text,
                        bbox=cell.bbox, role="value"),
                        *(_source_text(h, "column_header") for h in headers if year in h.text)]
                if row.label and len(printed) >= 2 and any(year != value for year, value in printed.items()):
                    # IR labels concatenate the metric, unit and sometimes a boundary cell.
                    # Retain the physical label while permitting a verbatim metric-only match.
                    metric = row.label.partition(" › ")[0].strip()
                    metric = NOTE_MARKER.sub("", unicodedata.normalize("NFKC", metric)).strip()
                    unit = re.search(r"[(（]([^()（）]+)[)）]$", metric)
                    aliases = {quote_key(row.label), quote_key(metric)}
                    if unit and is_unit_expression(unit[1]):
                        aliases.add(quote_key(metric[:unit.start()]))
                    context = {}
                    context_evidence = {}
                    for col, source in row.context_columns.items():
                        axis = next((CONTEXT_HEADINGS[h] for header in frame.column_sources.get(col, [])
                                     if (h := fold(header.text.strip())) in CONTEXT_HEADINGS), None)
                        if axis:
                            context[axis] = source.text
                            context_evidence[axis] = _source_text(source, "row")
                    extra = {"reported_context": context, "context_evidence": context_evidence} if context else {}
                    self.physical.append(dict(label=row.label, aliases=aliases, row_ref=f"{frame.object_id}/{row.row_id}",
                        row_context=" | ".join(filter(None, (frame.title, row.section, row.label, row.unit_raw))),
                        periods=list(printed), printed_cells=printed, evidence=evidence, **extra))

    def rows(self, label, exclusions=()):
        key = quote_key(label), tuple(exclusions)
        if key not in self.cache:
            physical = [{**row, "label": label} for row in self.physical if key[0] in row["aliases"]]
            native = self._native(label, key[1])
            merged = []
            remaining = list(native)
            for row in physical:
                candidates = [n for n in remaining if row["printed_cells"] == n["printed_cells"]]
                if len(candidates) > 1:
                    candidates = [n for n in candidates if n.get("reported_context") and all(
                        quote_key(v) in quote_key(row["row_context"]) for v in n["reported_context"].values())]
                if len(candidates) == 1:
                    other = candidates[0]
                    remaining.remove(other)
                    row = {**other, **row}
                elif any(n["printed_cells"] == row["printed_cells"] for n in remaining):
                    # Without a unique physical/native correspondence keep the native rows
                    # for that group. Both representations may describe the same source.
                    continue
                merged.append(row)
            self.cache[key] = [*merged, *remaining]
        return self.cache[key]

    def _native(self, label, exclusions):
        needle = quote_key(label)
        if len(needle) < (2 if any("\u3400" <= c <= "\u9fff" for c in needle) else 3):
            return []
        name = re.compile(r"[^a-z0-9\u3400-\u9fff]*".join(map(re.escape, needle)), re.I)
        rows = []
        for i, line in enumerate(self.lines):
            heading = self.headers[i]
            if not heading or not self.line_keys[i].startswith(needle[:min(4, len(needle))]):
                continue
            h, years = heading
            if i > h + 1:
                # A stack of printed metric labels followed by a block of digits
                # has column-major reading order. Adjacency cannot bind its last label.
                previous = self.lines[i - 1].strip()
                trailing_unit = re.search(r"\S.+[(（]([^()（）]+)[)）]$", previous)
                if trailing_unit and is_unit_expression(trailing_unit[1]):
                    continue
            region = []
            for j in range(i, min(i + 9, len(self.lines))):
                if self.headers[j] != heading or (j > i and self.line_keys[j].startswith(needle)):
                    break
                region.append(self.lines[j])
            source = "\n".join(region).strip()
            # NFKC can change length. Only use normalized offsets for matching.
            parts = [fold(unicodedata.normalize("NFKC", c)) for c in source]
            normalized = "".join(parts)
            offsets = [offset for offset, part in enumerate(parts) for _ in part] + [len(source)]
            match = name.match(normalized)
            if not match:
                continue
            end = match.end()
            # quote_key ignores parentheses, but a closing glyph belongs to the
            # printed label when extracting its adjoining unit or boundary.
            if label.rstrip().endswith((")", "）")) and normalized[end:end + 1] == ")":
                end += 1
            tail = normalized[end:]
            unmarked = NOTE_MARKER.sub(lambda marker: " " * len(marker[0]), tail)
            pattern = r"(?<![\w./-])" + r"\s+".join(f"({CELL})" for _ in years) + r"(?![\w.,/-])"
            cells = re.search(pattern, unmarked, re.I)
            if not cells or any(quote_key(word) in quote_key(tail[:cells.start()]) for word in exclusions):
                continue
            between = source[offsets[end]:offsets[end + cells.start()]]
            # In column-major PDF text the next metric label may precede this run
            # of values. Its trailing printed unit belongs to a different row.
            if any(re.search(r"\S.+[(（][^()（）]+[)）]\s*$", line) and
                   (nested := re.search(r"[(（]([^()（）]+)[)）]\s*$", line)) and is_unit_expression(nested[1])
                   for line in between.splitlines()):
                continue
            context = " ".join(source[:offsets[end + cells.start()]].split())
            extras = {}
            # A single explicitly headed qualifier between indicator and years can be read
            # independently of the model. Strip only a recognized, parenthesized unit.
            header = self.lines[h].strip()
            named = re.fullmatch(r"(?:key performance indicators?|indicators?|metrics?|指标|项目)\s+"
                r"(Boundary|Entity|Method|Denominator|统计边界|统计主体|方法|分母)",
                header[:ANNUAL_HEADER.search(header).start()].strip(), re.I)
            qualifier = " ".join(source[offsets[end]:offsets[end + cells.start()]].split())
            unit = re.match(r"^[(（]([^()（）]+)[)）]\s*", qualifier)
            if unit and is_unit_expression(unit[1]):
                qualifier = qualifier[unit.end():]
            if named and qualifier and not qualifier.startswith(("(", "（")) and not NOTE_MARKER.search(qualifier):
                axis = CONTEXT_HEADINGS[fold(named[1])]
                extras["reported_context"] = {axis: qualifier}
            # A note between or immediately after measurement columns belongs to its preceding cell.
            markers = {}
            printed = {}
            for n, year in enumerate(years, 1):
                start, stop = cells.span(n)
                printed[year] = source[offsets[end + start]:offsets[end + stop]].strip()
                after = tail[stop:(cells.start(n + 1) if n < len(years) else len(tail))]
                if marker := NOTE_MARKER.match(after.lstrip(" \t")):
                    markers[year] = marker[1]
            if markers:
                extras["cell_notes"] = markers
            rows.append(dict(label=label, row_ref=f"line-{i+1}", row_context=context,
                header=header, periods=years, printed_cells=printed, **extras))
        return rows

    def declared(self, clauses):
        rows = {}
        for key, clause in clauses.items():
            vocab = clause.reading.vocabulary
            for label in vocab.get("annual_read_labels", ()):
                for row in self.rows(label, vocab.get("annual_read_exclusions", ())):
                    cells = row["printed_cells"].values()
                    if (any(parse_number(c) is not None for c in cells)
                            and all(parse_number(c) is not None or EMPTY_PRINTED.fullmatch(c) for c in cells)):
                        rows.setdefault((key, row["row_ref"]), {**row, "clause_key": key})
        names = defaultdict(int)
        for row in rows.values():
            names[(row["clause_key"], quote_key(row["label"]))] += 1
        for row in rows.values():
            if names[(row["clause_key"], quote_key(row["label"]))] > 1:
                row["requires_ref"] = True
        return list(rows.values())

    def match(self, item, declared=()):
        label = item.get("label")
        if not isinstance(label, str) or not label.strip():
            return None
        exact = self.rows(label)
        candidates = exact or [r for r in declared if r["clause_key"] == item.get("clause_key")]
        if ref := item.get("row_ref"):
            matching = [r for r in candidates if r["row_ref"] == ref]
            return matching[0] if len(matching) == 1 else None
        if not exact:
            # Allow a paraphrase or unit suffix only when it names the declared printed row.
            candidates = [r for r in candidates if quote_key(r["label"]) in quote_key(label)
                          or quote_key(label) in quote_key(r["label"])]
        groups = item.get("measurements")
        measurements = groups if isinstance(groups, list) and not item.get("period") else [item]
        matches = [r for r in candidates if any(isinstance(m, dict)
            and same_printed(r["printed_cells"].get(m.get("period")), m.get("value")) for m in measurements)]
        if len(matches) > 1 and isinstance(attributes := item.get("attributes"), dict):
            qualifiers = [quote_key(attributes[k]) for k in ("reporting_entity", "reporting_boundary", "site")
                          if isinstance(attributes.get(k), str) and attributes[k].strip()]
            specific = [r for r in matches if any(q in quote_key(r["row_context"]) for q in qualifiers)]
            if specific:
                matches = specific
        return matches[0] if len(matches) == 1 else None


def same_printed(expected, actual):
    if not isinstance(actual, str) or not isinstance(expected, str):
        return False
    return expected.strip() == actual.strip() or (
        (number := parse_number(expected)) is not None and number == parse_number(actual)
    )


def reading_hint(row):
    return {key: value for key, value in row.items() if key not in {"evidence", "aliases", "context_evidence"}}


def item_columns(item):
    """Unpack a model row, preserving only applicable per-column overrides."""
    columns = item.get("measurements")
    if not isinstance(columns, list):
        yield item
        return
    base = {k: v for k, v in item.items() if k not in ("measurements", "value", "disclosure")}
    for col in columns:
        if not isinstance(col, dict):
            continue
        row = {**base, **col, "clause_key": item.get("clause_key")}
        if "relation" in col and "relation_reason" not in col:
            row.pop("relation_reason", None)
        if isinstance(base.get("attributes"), dict) and isinstance(col.get("attributes"), dict):
            row["attributes"] = {**base["attributes"], **col["attributes"]}
        yield row


def _notes_for_year(row, year, notes):
    if not EMPTY_PRINTED.fullmatch(row["printed_cells"].get(year, "")):
        return []
    markers = set(NOTE_MARKER.findall(unicodedata.normalize("NFKC", row["row_context"])))
    markers.add(row.get("cell_notes", {}).get(year))
    return [note for number, note, _ in notes if number in markers
            and (not (years := YEAR.findall(note)) or year in years)]


def missing_annual_periods(items, page, quantitative_keys, declared_rows, notes=()):
    expected = {(row["clause_key"], row["row_ref"]): row for row in declared_rows}
    declared = set(expected)
    read = defaultdict(set)
    for item in items:
        if not isinstance(item, dict) or (key := item.get("clause_key")) not in quantitative_keys:
            continue
        group = page.match(item, declared_rows)
        for cell in item_columns(item):
            row = page.match(cell, declared_rows) or group
            year = cell.get("period")
            if not row or not isinstance(year, str):
                continue
            applicable = _notes_for_year(row, year, notes)
            if applicable:
                disclosure = cell.get("disclosure")
                statement = disclosure.get("statement_raw") if isinstance(disclosure, dict) else None
                already_read = isinstance(statement, str) and bool(quote_key(statement)) and any(
                    quote_key(statement) in quote_key(note) for note in applicable)
            else:
                already_read = same_printed(row["printed_cells"].get(year), cell.get("value"))
            if already_read:
                identity = (key, row["row_ref"])
                expected.setdefault(identity, {**row, "clause_key": key})
                read[identity].add(cell["period"])
                if identity not in declared:
                    siblings = page.rows(row["label"])
                    for sibling in siblings:
                        if (sibling.get("evidence") or sibling.get("reported_context")
                                or quote_key(sibling["row_context"]) == quote_key(row["label"])):
                            other = (key, sibling["row_ref"])
                            expected.setdefault(other, {**sibling, "clause_key": key,
                                **({"requires_ref": True} if len(siblings) > 1 else {})})
    missing = []
    for identity, row in expected.items():
        notes_by_year = {}
        cells = {}
        for year, cell in row["printed_cells"].items():
            if year in read[identity]:
                continue
            applicable = _notes_for_year(row, year, notes)
            if len(applicable) == 1:
                notes_by_year[year] = applicable[0]
            if parse_number(cell) is not None or year in notes_by_year:
                cells[year] = cell
        if cells:
            note_hints = {"disclosure_notes": notes_by_year} if notes_by_year else {}
            missing.append({**reading_hint(row), "periods": list(cells), "printed_cells": cells, **note_hints})
    return missing



def numbered_notes(page_text):
    notes = []
    for line in page_text.splitlines():
        if match := NOTE_LINE.match(line):
            notes.append((match[1] or match[2], match[3].strip()))
    return notes


def numbered_note_row(label, period, page_text, note, marker, row_ref=None, annual_page=None):
    """Authorize a numbered absence only on a row that actually cites the note."""
    if not label or not period or not (key := quote_key(label)):
        return False
    stated_years = set(YEAR.findall(note))
    if stated_years and not stated_years.intersection(YEAR.findall(period)):
        return False
    # A disclosure on a notes-only page cannot prove the row that borrows it.
    matches = []
    for row in (annual_page or AnnualPage(page_text)).rows(label):
        if row_ref and row_ref != row["row_ref"]:
            continue
        for year in YEAR.findall(period):
            if _notes_for_year(row, year, [(marker, note, None)]):
                matches.append(row)
    return matches[0] if len(matches) == 1 else None
