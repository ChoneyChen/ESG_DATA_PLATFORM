"""Compact native-text hints for reading printed rows and their notes."""

from collections import Counter, defaultdict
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
BU_HEADING = re.compile(r"(?:BUs?|business units?|业务单元|事业部|业务分部)", re.I)
BU_CAPTION = re.compile(r"\bby (?:each |individual )?(?:BUs?|business units?)\b|按(?:业务单元|事业部|业务分部)", re.I)
CAPTION_UNIT = re.compile(r"\s*[(（](?:units?|单位)\s*[:：]\s*([^()（）]+)[)）]\s*$", re.I)
TOTAL_MEMBER = re.compile(r"total|grand total|all business units|合计|总计|全部业务单元", re.I)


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
    "production stage": "production_stage", "manufacturing stage": "production_stage", "生产工序": "production_stage",
}


def _source_text(source, role):
    return dict(object_id=source.object_id, object_type=source.object_type, page_index=source.page_index,
                excerpt=source.text, bbox=source.bbox, role=role)


class AnnualPage:
    """Page-local row candidates. A number is never a row identifier."""

    def __init__(self, page_text, frames=(), page_index=0):
        self.lines = page_text.splitlines()
        self.page_text = page_text
        self.page_index = page_index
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
                    if frame.title and BU_CAPTION.search(frame.title):
                        cols = [col for col, headings in frame.column_sources.items()
                                if any(BU_HEADING.fullmatch(h.text.strip()) for h in headings)]
                        if len(cols) != 1:
                            continue
                        col = cols[0]
                        source = row.context_columns.get(col)
                        if source is None and len(row.label_sources) == 1 and row.label == row.label_sources[0].text:
                            other_cols = set(frame.column_sources) - {c.column_id for c in row.cells}
                            if other_cols == {col}:
                                source = row.label_sources[0]
                        if source:
                            member = source.text.strip()
                            self.physical[-1]["member_table"] = dict(title=frame.title, table_ref=frame.object_id,
                                member=member, scope_source={**_source_text(source, "row"), "row_id":row.row_id, "column_id":col},
                                headings=[*({**_source_text(h, "column_header"), "column_id":col} for h in frame.column_sources[col]),
                                          *(_source_text(t, "table") for t in frame.title_sources if BU_CAPTION.search(t.text))])
        self._business_rows = None

    def _native_business_rows(self):
        headers = [i for i, group in self.headers.items() if group and group[0] == i
                   and (years := ANNUAL_HEADER.search(self.lines[i]))
                   and BU_HEADING.fullmatch(self.lines[i][:years.start()].strip()) and not self.lines[i][years.end():].strip()]
        if not headers:
            return []
        captions = [i for i, line in enumerate(self.lines) if BU_CAPTION.search(line)
                    and (CAPTION_UNIT.search(line) or BU_CAPTION.search(line).end() == len(line.rstrip()))]
        offsets, offset = [], 0
        for line in self.page_text.splitlines(keepends=True):
            offsets.append(offset)
            offset += len(line)
        def location(line, span, column, role):
            start, end = span
            return dict(object_type="pdf_page", object_id=f"pdf-page-{self.page_index+1}", page_index=self.page_index,
                        excerpt=self.lines[line][start:end], char_start=offsets[line]+start, char_end=offsets[line]+end,
                        row_id=f"line-{line+1}", column_id=column, role=role)
        rows = []
        for h in headers:
            # Detached captions occur in column-major PDF text. A sole named title
            # and sole BU header can still identify the table. Multiple tables need local titles.
            nearby = [i for i in captions if i < h and not any(line.strip() for line in self.lines[i+1:h])]
            chosen = nearby or (captions if len(headers) == len(captions) == 1 else [])
            if len(chosen) != 1:
                continue
            title = self.lines[chosen[0]].strip()
            title_start = self.lines[chosen[0]].index(title)
            headings = [location(chosen[0],(title_start,title_start+len(title)),None,"table"),
                        location(h,BU_HEADING.search(self.lines[h]).span(),"business_segment","column_header")]
            years = list(YEAR.finditer(self.lines[h]))
            pattern = re.compile(r"^\s*(\S(?:.*?\S)?)\s+" + r"\s+".join(f"({CELL})" for _ in years) + r"\s*$", re.I)
            for i in range(h+1, len(self.lines)):
                if not self.lines[i].strip():
                    continue
                cells = pattern.fullmatch(self.lines[i])
                if not cells or not any(c.isalpha() for c in cells[1]):
                    break
                ref = f"line-{i+1}"
                evidence = {year[0]:[location(i,cells.span(n),year[0],"value"),location(h,year.span(),year[0],"column_header")]
                            for n,year in enumerate(years,2)}
                rows.append(dict(label=cells[1], row_ref=ref, printed_cells={year[0]:cells[n] for n,year in enumerate(years,2)},
                    evidence=evidence, member_table=dict(title=title,table_ref=f"line-{h+1}",member=cells[1],
                    headings=headings, scope_source=location(i,cells.span(1),"business_segment","row"))))
        return rows

    def business_rows(self):
        if self._business_rows is None:
            physical = [row for row in self.physical if "member_table" in row]
            native = self._native_business_rows()
            def identity(row):
                table = row["member_table"]
                return quote_key(table["title"]), quote_key(table["member"]), tuple(sorted(row["printed_cells"].items()))
            physical_counts = Counter(identity(row) for row in physical)
            native_counts = Counter(identity(row) for row in native)
            combined = physical + [row for row in native if not (
                physical_counts[identity(row)] == native_counts[identity(row)] == 1)]
            self._business_rows = []
            for row in combined:
                table = row["member_table"]
                member = table["member"]
                context = {} if TOTAL_MEMBER.fullmatch(member) else {"business_segment": member}
                self._business_rows.append({**row, "label":member, "row_context":f"{table['title']} | {member}",
                    "periods":list(row["printed_cells"]), "reported_context":{**row.get("reported_context",{}), **context},
                    "context_evidence":{**row.get("context_evidence",{}), "business_segment":table["scope_source"]}})
        return self._business_rows

    def _business_match(self, item, label, declared):
        key = quote_key(label)
        references = {r["row_ref"] for r in declared if r.get("clause_key") == item.get("clause_key") and "member_table" in r}
        rows = []
        for row in self.business_rows():
            table = row["member_table"]
            caption = CAPTION_UNIT.sub("", table["title"]).strip()
            if key in {quote_key(caption), quote_key(table["title"])} or (row["row_ref"] in references and (
                    key == quote_key(table["member"]) or (not key and item.get("row_ref") == row["row_ref"]))):
                rows.append(row)
        if not rows:
            return False, None
        if ref := item.get("row_ref"):
            rows = [row for row in rows if row["row_ref"] == ref]
        if len({r["member_table"]["table_ref"] for r in rows}) != 1:
            return True, None
        values = [v for v in item_columns(item) if isinstance(v.get("value"), str) and isinstance(v.get("period"), str)]
        for value in values:
            attributes = value.get("attributes")
            segment = attributes.get("business_segment") if isinstance(attributes, dict) else None
            if isinstance(segment, str) and segment.strip():
                rows = [row for row in rows if quote_key(segment) == quote_key(row["member_table"]["member"])]
            if isinstance(unit := value.get("unit"), str) and unit.strip():
                rows = [row for row in rows if not (printed := CAPTION_UNIT.search(row["member_table"]["title"]))
                        or quote_key(unit) == quote_key(printed[1])]
            rows = [row for row in rows if same_printed(row["printed_cells"].get(value["period"]), value["value"])]
        return True, rows[0] if values and len(rows) == 1 else None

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
                if BU_CAPTION.search(label) and "business_segment" in clause.attributes:
                    members = [row for row in self.business_rows()
                               if quote_key(CAPTION_UNIT.sub("",row["member_table"]["title"])) == quote_key(label)]
                    for row in members:
                        rows[(key,row["row_ref"])] = {**row, "clause_key":key}
                    if members:
                        continue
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

    def match(self, item, declared=(), *, business_units=False):
        label = item.get("label")
        label = label.strip() if isinstance(label, str) else ""
        if business_units or any("member_table" in r and r["clause_key"] == item.get("clause_key") for r in declared):
            applies, row = self._business_match(item,label,declared)
            if applies:
                return row
        if not label:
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
    return {key: value for key, value in row.items() if key not in {"evidence", "aliases", "context_evidence", "member_table"}}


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
