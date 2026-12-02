"""Lexical fallback for clause phrases; no indicator names or model meanings."""
import re
import unicodedata
from .normalize import fold

_FUNCTION_WORDS = frozenset("a an the of for to in on at by from with and or is are be that which as total amount number".split())


def word_set(text):
    words = re.findall(r"[a-z]+", unicodedata.normalize("NFKC", text).casefold())
    return {word[:-3] + "y" if word.endswith("ies") else
        word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word
        for word in words if word not in _FUNCTION_WORDS}


class LexicalQuery:
    """Compile distinct word groups once for a clause's text-layer search."""

    def __init__(self, terms):
        self.patterns = []
        self.groups = {}
        for term in terms:
            if term.startswith("re:"):
                self.patterns.append((term, re.compile(term[3:], re.I)))
                continue
            for variant in (term, re.sub(r"[（(][^（）()]*[）)]", " ", term)):
                words = frozenset(word_set(variant))
                if words:
                    self.groups.setdefault(words, variant.strip())

    def matches(self, observed_words, folded_text):
        return [term for term, pattern in self.patterns if pattern.search(folded_text)] + [
            phrase for words, phrase in self.groups.items() if words <= observed_words]


def lexical_score(terms, text):
    return len(LexicalQuery(terms).matches(word_set(text), fold(text)))


_SENTENCE_END = re.compile(r'[。！？!?][”’"\)）】]*\s*|\.[”’"\)）】]*(?=\s|$)\s*|\n[ \t]*\n')
_ABBREVIATIONS = frozenset({"mr", "mrs", "ms", "dr", "prof", "sr", "jr", "vs", "fig", "no", "inc", "ltd", "co"})


def sentence_ranges(text):
    """Keep source offsets while avoiding decimal and abbreviation fragments."""
    ranges = []
    start = 0
    for match in _SENTENCE_END.finditer(text):
        if text[match.start()] == ".":
            prefix = text[:match.start()]
            token = re.search(r"[A-Za-z]+$", prefix)
            if (token and token[0].casefold() in _ABBREVIATIONS
                or re.search(r"\b(?:[A-Za-z]\.)+[A-Za-z]$", prefix)
                or re.search(r"\b[A-Z]$", prefix)):
                continue
        ranges.append((start, match.end()))
        start = match.end()
    if start < len(text):
        ranges.append((start, len(text)))
    return ranges
