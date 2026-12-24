"""fact_rules.py — H447: the pure rules the fact timeline (``bitemporal.py``) applies.

* **names** — two spellings that differ only in case, width or spacing are one entity
  (:func:`fold`). Anything looser ("Dana" / "Dana Pop") is the owner's call: a merge.
* **predicates** — which ones hold several values at once (two daughters, two hobbies) and
  so never contradict each other.
* **trust** — where a fact starts by who said it, and how the owner's verdicts move it.
  Hearing a statement again never raises it: repetition is not evidence, and it is the
  cheapest thing for a hostile text to do.
* **ranking** — BM25 over the facts true now, weighted by trust.
"""

from __future__ import annotations

import functools
import math
import re
import unicodedata

# ── names ─────────────────────────────────────────────────────────────────────


@functools.lru_cache(maxsize=20_000)
def _fold(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def fold(value: object) -> str:
    """The comparison key of a name or predicate. A row written before names were checked
    can hold a list or a dict: it folds to its own repr and matches only itself."""
    return _fold(value) if isinstance(value, str) else repr(value)


def predicate_key(value: object) -> str:
    return fold(value).replace(" ", "_").replace("-", "_")


# Relations of which a person normally has several at the same time. Everything else
# (lives_in, works_at, wife…) holds one value, so a new one closes the old one.
_MULTI = frozenset({
    "is_a", "related_to", "likes", "knows", "owns", "uses", "speaks",
    "daughter", "daughters", "son", "sons", "child", "children", "kid", "kids",
    "brother", "brothers", "sister", "sisters", "sibling", "siblings",
    "friend", "friends", "colleague", "colleagues", "cousin", "cousins",
    "uncle", "aunt", "nephew", "niece", "grandson", "granddaughter",
    "neighbour", "neighbor", "pet", "pets", "dog", "dogs", "cat", "cats",
    "hobby", "hobbies", "project", "projects", "client", "clients",
})


def is_multi(predicate: object) -> bool:
    return predicate_key(predicate) in _MULTI


# ── trust ─────────────────────────────────────────────────────────────────────

TRUST_OWNER = 0.9          # the owner stated, approved or corrected it
TRUST_DEFAULT = 0.6        # heard in the owner's conversation, or nobody recorded where
TRUST_OUTSIDE = 0.4        # read somewhere: a capture, pasted text, another user
STEP_HELPFUL = 0.1
STEP_UNHELPFUL = 0.2
RECALL_FLOOR = 0.3         # below it a fact is kept and shown, but not recalled
PROTECT_FROM = 0.8         # from it, or once marked right, only the owner replaces the fact

OWNER_SOURCES = frozenset({"owner", "approved"})
# Whose words are the owner's own. A fact from anywhere else (a file, a page, another
# user, a row with no recorded source) is recalled as untrusted until the owner confirms it.
OWN_WORDS = OWNER_SOURCES | {"conversation"}


def initial_trust(source: str) -> float:
    if source in OWNER_SOURCES:
        return TRUST_OWNER
    return TRUST_DEFAULT if source in ("conversation", "") else TRUST_OUTSIDE


def trust_of(fact: dict) -> float:
    value = fact.get("trust")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return TRUST_DEFAULT
    return min(1.0, max(0.0, float(value)))


def moved(trust: float, helpful: bool) -> float:
    step = STEP_HELPFUL if helpful else -STEP_UNHELPFUL
    return round(min(1.0, max(0.0, trust + step)), 2)


def is_own_word(fact: dict) -> bool:
    return bool(fact.get("confirmed_at")) or fact.get("source") in OWN_WORDS


# ── ranking ───────────────────────────────────────────────────────────────────

_WORD = re.compile(r"\w+")
_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")
_STOP_WORDS = """
a an and are as at be been but by can could did do does for from had has have he her his how i if in
is it its me my of on or our she so tell than that the their them they this to us was we were what when
where which who whom why will with would you your
ai al ale am ar are as au ca care ce cel cea cine cu cum cui cat cand da de din e ea ei el este eu fi
fost in la lui ma mi mai mea meu ne nu o pe pentru sa sau se si spune sunt ta te tu un una unde unei
unui va vom vreau
"""
_STOP = frozenset(_STOP_WORDS.split())
_K1, _B = 1.2, 0.75


def sentence(fact: dict) -> str:
    """How a fact reads in recall: ``Dana lives in Cluj``."""
    predicate = str(fact.get("predicate", "")).replace("_", " ")
    return " ".join(f"{fact.get('subject', '')} {predicate} {fact.get('object', '')}".split())


@functools.lru_cache(maxsize=20_000)
def _words(text: str) -> tuple[str, ...]:
    """Folded words without diacritics: a question is often typed without them."""
    plain = "".join(ch for ch in unicodedata.normalize("NFKD", _fold(text)) if not unicodedata.combining(ch))
    return tuple(_WORD.findall(plain.replace("_", " ")))


def plain(text: str) -> str:
    """The words of *text*, folded, without diacritics or punctuation."""
    return " ".join(_words(text))


def _same_word(asked: str, stored: str) -> bool:
    if asked == stored:
        return True
    if _CJK.search(stored):                    # no spaces between words: the name sits inside the run
        return stored in asked or asked in stored
    short, long = sorted((asked, stored), key=len)
    return len(short) >= 4 and len(long) - len(short) <= 3 and long.startswith(short)   # live / lives


def word_scores(query: str, texts: list[str]) -> list[float]:
    """How well each of *texts* answers *query* by its words (BM25), 0 for one that shares no
    meaningful word with it."""
    docs = [_words(text) for text in texts]
    asked = [w for w in dict.fromkeys(_words(query)) if w not in _STOP][:32]
    average = sum(map(len, docs)) / (len(docs) or 1) or 1.0
    scores = [0.0] * len(docs)
    for word in asked:
        counts = [sum(_same_word(word, w) for w in words) for words in docs]
        found = sum(1 for c in counts if c)
        if not found:
            continue
        idf = math.log(1 + (len(docs) - found + 0.5) / (found + 0.5))
        for i, count in enumerate(counts):
            if count:
                length = _K1 * (1 - _B + _B * len(docs[i]) / average)
                scores[i] += idf * count * (_K1 + 1) / (count + length)
    return scores


def rank(query: str, facts: list[dict], limit: int) -> list[tuple[dict, float]]:
    """The facts that share a meaningful word with *query*, best first."""
    scores = word_scores(query, [sentence(f) for f in facts])
    hits = [(f, score * trust_of(f)) for f, score in zip(facts, scores, strict=True) if score > 0]
    hits.sort(key=lambda hit: (-hit[1], -hit[0].get("ingested_at", 0), -hit[0]["id"]))
    return hits[:max(1, limit)]
