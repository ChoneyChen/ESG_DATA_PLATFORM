"""Rank PDF pages from the selected clauses and explain the fixed-budget selection."""

import re
from collections import defaultdict
from dataclasses import dataclass

from esg_clauses.search import compile_search_plan
from esg_data.normalize import fold
from esg_data.text_search import LexicalQuery, word_set

from .page_reading import ANNUAL_HEADER, AnnualPage


PAGE_SHORTLIST = 8
MEASUREMENT_LINE = re.compile(r"^[ \t]*[-−<>≈]?\d[\d,. ]*(?:%|[ \t]*[A-Za-z]{1,4})?[ \t\r]*$", re.M)
TABLE_NUMBER = re.compile(r"(?<![\w.,])[-−<>≈]?\d[\d,]*(?:\.\d+)?%?(?![\w.,])")
ROW_END = re.compile(r"(?<![\w.,-])\d[\d,.]*(?:\s*[%％])?\s*$")


def disclosure_table(text):
    if len(MEASUREMENT_LINE.findall(text)) >= 6:
        return True
    counts = [len(TABLE_NUMBER.findall(line)) for line in text.splitlines()]
    return sum(count >= 2 for count in counts) >= 3 and sum(counts) >= 12


@dataclass
class Match:
    score: float
    basis: str
    terms: list[str]
    direct_match: bool = False
    exact: bool = False
    annual: bool = False


class PageQuery:
    def __init__(self, clause):
        intent = compile_search_plan(clause)["page"]
        phrases = list(dict.fromkeys([*intent["exact_terms"], *intent["positive_terms"]]))
        self.terms = [(term, fold(term), term in intent["exact_terms"]) for term in phrases if not term.startswith("re:")]
        self.lexical = LexicalQuery(phrases)
        self.vocabulary = []
        for terms in intent["vocabulary_groups"].values():
            self.vocabulary.append([re.compile(term[3:] if term.startswith("re:") else re.escape(fold(term)), re.I)
                                    for term in terms])
        self.has_quantities = clause.data_kind == "quantitative"
        self.permits_percent = clause.value.unit_dimension in {"ratio", "percent"}

    def alias_matches(self, text):
        matches = []
        for patterns in self.vocabulary:
            hit = next((match for pattern in patterns if (match := pattern.search(text))), None)
            if hit is None:
                return []
            matches.append(hit[0])
        return matches

    def match(self, normalized, words):
        literal = [(term, exact) for term, folded, exact in self.terms if folded in normalized]
        if literal:
            score = sum(3 if exact else 1 for _, exact in literal)
            result = Match(score, "phrase", [term for term, _ in literal], exact=any(exact for _, exact in literal))
        else:
            words_hit = self.lexical.matches(words, normalized)
            result = Match(len(words_hit), "word_group" if words_hit else "none", words_hit)
        result.direct_match = bool(result.score)
        aliases = self.alias_matches(normalized)
        if not aliases:
            return result
        result.score += 0.25
        if result.basis == "none":
            result.basis = "vocabulary"
        result.terms.extend(aliases)
        if self.has_quantities:
            for line in normalized.splitlines():
                amount = ROW_END.search(line)
                if not amount or (line.rstrip().endswith(("%", "％")) and not self.permits_percent):
                    continue
                if re.fullmatch(r"(?:19|20)\d{2}", amount[0].strip()):
                    continue
                hits = self.alias_matches(line[:amount.start()])
                if hits:
                    result.basis = "vocabulary_value_row"
                    result.terms = [*hits, amount[0].strip()]
                    result.score += 2
                    break
        return result


def page_plan(pages, clauses, page_limit, hint_pages=(), *, record=None):
    """Report a per-clause ranking only when the caller stores a planning diagnostic."""
    by_index = {page.page_index: page.text for page in pages}
    hints = set(hint_pages) & by_index.keys()
    unreadable = {i for i, text in by_index.items() if len(text.strip()) < 80}
    table_pages = {i for i, text in by_index.items() if len(MEASUREMENT_LINE.findall(text)) >= 6}
    queries = {key: PageQuery(clause) for key, clause in clauses.items()}
    matches = {key: {} for key in clauses}
    literal_targets = {key: clause for key, clause in clauses.items() if clause.reading.vocabulary.get("annual_read_labels")}
    for i, text in by_index.items():
        folded, words = fold(text), word_set(text)
        for key, query in queries.items():
            matches[key][i] = query.match(folded, words)
        if literal_targets and ANNUAL_HEADER.search(text):
            for row in AnnualPage(text).declared(literal_targets):
                hit = matches[row["clause_key"]][i]
                if not hit.annual:
                    hit.score += 8
                    hit.direct_match = True
                hit.annual, hit.basis = True, "printed_annual_row"
                hit.terms = [row["label"]]
    # A different clause's broad vocabulary hit cannot break this clause's page tie.
    breadth = {i: sum(scored[i].direct_match for scored in matches.values()) for i in by_index}
    rank = {i: sum(scored[i].score for scored in matches.values()) + 2 * (i in table_pages) for i in by_index}
    jobs = defaultdict(list)
    decisions = {}
    limited = []
    for key, scored in matches.items():
        def priority(i):
            hit = scored[i]
            return (not hit.annual, not hit.exact, -hit.score, i not in hints, i not in table_pages, -breadth[i], i)

        ranked = sorted((i for i in by_index if scored[i].score), key=priority)
        focus = set(ranked[:PAGE_SHORTLIST]) | {i for i in ranked if scored[i].score >= 3 and i in table_pages}
        adjacent = {other for i in ranked[:3] for other in (i - 1, i + 1) if other in by_index}
        if not focus:
            focus = set(sorted(by_index, key=lambda i: (i not in table_pages, -rank[i], i))[:PAGE_SHORTLIST])
        order = sorted(focus | adjacent | unreadable | hints, key=priority)
        if len(order) > page_limit:
            limited.append(key)
        for i in order[:page_limit]:
            jobs[i].append(key)
        if record:
            routes = {i: [name for name, group in (("lexical" if ranked else "fallback", focus),
                      ("adjacent", adjacent), ("weak_text", unreadable), ("hint", hints)) if i in group] for i in order}
            decisions[key] = (order, routes, {i: n for n, i in enumerate(ranked, 1)})

    shared_tables = [i for i in jobs if disclosure_table(by_index[i])]
    for key, scored in matches.items():
        room = page_limit - sum(key in targets for targets in jobs.values())
        extra = (i for i in shared_tables if scored[i].score and key not in jobs[i])
        for i in sorted(extra, key=lambda i: (-scored[i].score, -rank[i], i))[:room]:
            jobs[i].append(key)
            if record:
                order, routes, _ = decisions[key]
                order.append(i)
                routes[i] = ["shared_table"]
        if record:
            order, routes, lexical_ranks = decisions[key]
            positions = {i: n for n, i in enumerate(order, 1)}
            rows = []
            for i, hit in scored.items():
                position = positions.get(i)
                status = ("outside_shortlist" if position is None else
                          "page_limit" if position > page_limit else "selected")
                rows.append({"page_index": i, "rank": position, "decision": status, "routes": routes.get(i, []),
                             "lexical_rank": lexical_ranks.get(i), "annual_row": hit.annual, "exact_label": hit.exact,
                             "numeric_table": i in table_pages, "matched_clause_count": breadth[i],
                             "score": hit.score, "basis": hit.basis, "terms": hit.terms})
            record(key, {"clause_key": key, "contract_digest": clauses[key].clause_digest,
                         "page_limit": page_limit, "pages": rows})
    ordered = sorted(jobs, key=lambda i: (i not in hints, i not in table_pages, -rank[i], i))
    return [[i, jobs[i]] for i in ordered], limited
