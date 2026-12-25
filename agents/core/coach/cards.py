"""cards.py — question-and-answer cards for the Learning Coach.

  * :func:`card_from_fact` turns one supplied fact into a card by blanking its answer. The
    words are the owner's own: nothing is generated, and a fact with no clear answer is
    refused with a request to name it.
  * :func:`check_answer` grades a typed answer against the card's own answer, on the 0-5
    scale :func:`~agents.core.coach.pack.review` takes, and schedules the card with it.

The grading compares spelling, not meaning: a synonym is graded wrong, so a caller must let
the owner grade by hand instead. Pure, offline and stateless, like the rest of the pack.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from itertools import groupby

from .pack import review

BLANK = "____"
MAX_FACT_CHARS = 2000
MAX_ANSWER_CHARS = 1000

#: Where a fact splits when no answer is named: "term: meaning", then the first such verb.
_SPLITS = (
    re.compile(r"^(?P<left>[^:]+:)\s+(?P<right>.+)$"),
    re.compile(r"^(?P<left>.+?\s(?:is|are|was|were|means|equals|este|sunt|era|erau|înseamnă|=))"
               r"\s+(?P<right>.+)$", re.IGNORECASE),
)
_FILLER = frozenset({"the", "a", "an", "it", "its", "is", "was", "are", "este", "e", "un", "o"})
#: Punctuation that changes an answer; every symbol (+ < ≤ √ ° €) does too, but for these.
_SIGNS = frozenset("-*/#%‰&")
_NO_SIGNS = frozenset("©®™")
_APOSTROPHES = str.maketrans("", "", "'`\u00b4\u2019\u02bc")
_DASHES = str.maketrans("\u2212\u2013\u2014", "---")


def _part(ch: str) -> str:
    """``"w"`` for a character of a word (its marks included), *ch* for a sign, else ``""``."""
    kind = unicodedata.category(ch)[0]
    if ch.isalnum() or ch == "_" or kind == "M":
        return "w"
    return ch if ch in _SIGNS or (kind == "S" and ch not in _NO_SIGNS) else ""


def _tokens(text: str) -> list[str]:
    """The words and signs of *text*, each sign on its own; other punctuation does not count."""
    text = unicodedata.normalize("NFC", text).translate(_APOSTROPHES).translate(_DASHES)
    text = re.sub(r"(?<=[^\W\d])-(?=[^\W\d])", " ", text)
    tokens: list[str] = []
    for part, run in groupby(text, _part):
        if part:
            same = "".join(run)
            tokens += [same] if part == "w" else same      # "++" is two signs
    return tokens


def _wanted(answer: str) -> list[str]:
    """What must be typed: the card's answer without its leading "the" or "it is". A small
    word in capitals is a name ("E minor", "O negative", "IT security") and stays."""
    tokens = _tokens(answer)
    while len(tokens) > 1 and tokens[0].casefold() in _FILLER and not tokens[0].isupper():
        tokens.pop(0)
    return [token.casefold() for token in tokens]


def _without_accents(text: str) -> str:
    """*text* without accents; a number stays as it is (10² is not 102), and so do the marks
    that are letters of their own in other scripts."""
    if text.isnumeric():
        return text
    return "".join(ch for ch in unicodedata.normalize("NFKD", text) if not "\u0300" <= ch <= "\u036f")


def _one_slip(a: str, b: str) -> bool:
    """One letter added, left out or changed, or two neighbours swapped, in a longer word."""
    if min(len(a), len(b)) < 5 or not (a.isalpha() and b.isalpha()) or abs(len(a) - len(b)) > 1:
        return False
    i = next((n for n, (x, y) in enumerate(zip(a, b, strict=False)) if x != y), min(len(a), len(b)))
    a, b = a[i:], b[i:]
    return a[1:] == b[1:] or a[1:] == b or a == b[1:] or (a[:2] == b[:2][::-1] and a[2:] == b[2:])


def _grade(expected: list[str], typed: list[str]) -> tuple[int, str]:
    while len(typed) > len(expected) and typed[0] in _FILLER:
        typed = typed[1:]
    if not typed:
        return 0, "no answer"
    if typed == expected:
        return 5, "correct"
    want, got = [_without_accents(t) for t in expected], [_without_accents(t) for t in typed]
    if len(want) == len(got) and all(w == g or _one_slip(w, g) for w, g in zip(want, got, strict=True)):
        return 4, "almost"
    return (2, "partly") if (set(want) & set(got)) - _FILLER else (1, "wrong")


def card_from_fact(fact: str, answer: str = "") -> dict:
    """One card out of *fact*: the fact with *answer* blanked is the question.

    Without *answer* the fact is split after "term:" or after its first "is"/"are"/"was"/...
    The id depends only on the question and answer, so the same fact is the same card.
    Raises ``ValueError`` with the reason when the fact gives no card.
    """
    fact, answer = " ".join(str(fact).split()), " ".join(str(answer).split())
    if not fact:
        raise ValueError("no fact given: type a sentence to remember")
    if fact.endswith("?"):
        raise ValueError("this is a question, not a fact: type it with its answer, as one sentence")
    if answer:
        there = re.compile(r"(?<!\w)" + re.escape(answer) + r"(?!\w)", re.IGNORECASE)
        found = there.search(fact)
        if found is None:
            raise ValueError("the fact does not contain that answer: type the answer as the fact words it")
        answer, question = found.group(), there.sub(BLANK, fact)
    else:
        split = next((m for m in (pattern.match(fact) for pattern in _SPLITS) if m), None)
        if split is None:
            raise ValueError("no clear answer in this fact: type the part to ask for as the answer")
        answer, question = split["right"].rstrip(" .;!"), f"{split['left']} {BLANK}"
    if not _tokens(answer) or len(answer) > MAX_ANSWER_CHARS:
        raise ValueError("no answer that can be typed and compared: type a shorter part of the fact as the answer")
    if not _tokens(question.replace(BLANK, " ")):
        raise ValueError("nothing is left to ask once the answer is blanked: type a longer fact")
    slug = re.sub(r"[^a-z0-9]+", "-", _without_accents(question).lower()).strip("-")[:48].strip("-")
    digest = hashlib.sha256(f"{question}\0{answer}".encode()).hexdigest()[:8]
    return {"id": f"{slug or 'card'}-{digest}", "label": question, "question": question, "answer": answer}


def check_answer(card: dict, typed: str, *, now_day: int = 0) -> dict:
    """Grade *typed* against ``card["answer"]`` and apply that grade as a review.

    5 the same words (case, punctuation and a leading "the"/"it is" aside), 4 the same but
    for accents or one letter in a longer word, 2 some of the words, 1 none of them (small
    words such as "the" do not count), 0 nothing typed.
    Numbers and signs must match. Raises ``ValueError`` for a card with no usable answer or
    with schedule fields that are not numbers.
    """
    expected = card.get("answer")
    if not isinstance(expected, str) or not expected.strip():
        raise ValueError("this card has no answer to compare with: grade it by hand, 0 to 5")
    if len(expected) > MAX_ANSWER_CHARS or not (want := _wanted(expected)):
        raise ValueError("this card's answer cannot be compared with typed text: grade it by hand, 0 to 5")
    quality, verdict = _grade(want, [token.casefold() for token in _tokens(typed)])
    try:
        reviewed = review(card, quality, now_day=now_day)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("this card's schedule is damaged: its interval, ease and repetitions "
                         "must be numbers") from None
    return {"quality": quality, "verdict": verdict, "expected": expected, "card": reviewed}
