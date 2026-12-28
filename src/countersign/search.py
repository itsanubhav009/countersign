"""Two ways to find policy text. The evals compare them."""

import math
import re
from collections import Counter
from functools import cache
from pathlib import Path
from typing import NamedTuple

FOLDER = Path(__file__).parent / "policies"
_STOP = """
a an and are as at be been before but by can could do does for from had has have how i if in is it
its me my not of on or our please so than that the their then there they this to was we what when
which will with would you your
"""
STOP_WORDS = frozenset(_STOP.split())


class Section(NamedTuple):
    document: str
    title: str
    text: str


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def _terms(text: str) -> list[str]:
    """Words without stop words and common endings, so "refunded" finds "refund"."""
    terms = []
    for word in _words(text):
        if word in STOP_WORDS:
            continue
        for ending in ("ations", "ation", "ing", "ed", "es", "s", "e"):
            if word.endswith(ending) and len(word) - len(ending) >= 4:
                word = word.removesuffix(ending)
                break
        terms.append(word)
    return terms


@cache
def documents() -> dict[str, str]:
    return {path.stem: path.read_text() for path in sorted(FOLDER.glob("*.md"))}


@cache
def sections() -> tuple[Section, ...]:
    found = []
    for name, text in documents().items():
        for part in text.split("\n## ")[1:]:
            title, body = part.split("\n", 1)
            found.append(Section(name, title.strip(), " ".join(body.split())))
    return tuple(found)


def _as_result(section: Section) -> str:
    return f"{section.title} ({section.document}): {section.text}"


def by_word_count(query: str, limit: int = 1) -> list[str]:
    """The obvious first version: whole documents, ranked by how often the query's words occur."""
    wanted = set(_words(query))
    scores = {name: sum(w in wanted for w in _words(text)) for name, text in documents().items()}
    best = sorted(scores, key=lambda name: -scores[name])[:limit]
    return [documents()[name] for name in best if scores[name]]


@cache
def _index() -> tuple[list[Counter[str]], dict[str, float], float]:
    counts = [Counter(_terms(f"{s.title} {s.title} {s.document} {s.text}")) for s in sections()]
    n = len(counts)
    seen_in = Counter(term for count in counts for term in count)
    rarity = {t: math.log(1 + (n - df + 0.5) / (df + 0.5)) for t, df in seen_in.items()}
    return counts, rarity, sum(c.total() for c in counts) / n


def by_bm25(query: str, limit: int = 3) -> list[str]:
    """BM25 over sections: rare words count for more, and long sections get no advantage."""
    counts, rarity, average = _index()
    k1, b = 1.5, 0.75
    terms = set(_terms(query))
    scored = []
    for section, count in zip(sections(), counts, strict=True):
        length = 1 - b + b * count.total() / average
        score = sum(rarity[t] * count[t] * (k1 + 1) / (count[t] + k1 * length)
                    for t in terms if count[t])  # fmt: skip
        if score:
            scored.append((score, section))
    scored.sort(key=lambda pair: -pair[0])
    return [_as_result(section) for _, section in scored[:limit]]


def is_quote(text: str) -> bool:
    """Whether this passage really is in the policies, apart from spacing, case and quote marks.

    A passage may include the title that search results start with: the model copies what it saw.
    """

    def plain(value: str) -> str:
        return " ".join(value.lower().replace("`", "").split()).strip(" .\"'“”")

    wanted = plain(text)
    sources = [*documents().values(), *map(_as_result, sections())]
    return len(wanted) >= 20 and any(wanted in plain(source) for source in sources)
