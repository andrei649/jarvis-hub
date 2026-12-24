"""Read the balances or transactions CSV a bank, or Excel, exports.

An export is accepted with ``;``, ``,``, a tab or ``|`` between the columns, with a byte
order mark, with a few lines above the header, and with amounts written ``12,450.32``,
``12.450,32``, ``-45,90``, ``45.90-`` or ``(45.90)``.

How a file is read. The kind of each column (amounts, dates, words for debit and credit)
comes from its cells. From those, every way the amounts could be read is written out as a
:class:`_Reading`, and :func:`_decide` compares them: a running balance that follows one of
them settles it, and two that are left and differ refuse the file. A column name is only used
to rule a reading out or to prefer one, never to change what a reading gives. So a column
under a name nobody foresaw leads to the same figures or to a refusal, not to other figures.

Every refusal is a :class:`BankFileError` naming the file, the column or the line, and what
to change. Of the file's own text it quotes column names and an unknown word for debit or
credit, both cut short, because the reason is shown in chat. A transaction without a date is
kept out of the figures with a note, and so are totals, captions and payments the bank says
did not go through.
"""
from __future__ import annotations

import contextlib
import csv
import io
import itertools
import math
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path

from agents.core import owner_clock

#: Tens of thousands of lines; a larger file is refused, never half read.
MAX_BYTES = 5 * 1024 * 1024
#: Lines a bank may print above the column names (account holder, period, ...).
_HEADER_SEARCH = 40
_DELIMITERS = (";", ",", "\t", "|")

_ACCOUNT = ("account", "iban", "account number", "account no", "account name", "account iban",
            "cont", "numar cont", "nr cont", "contul", "cont iban", "denumire cont", "nume cont")
_BALANCE = ("balance", "current balance", "available balance", "closing balance", "account balance",
            "sold", "sold curent", "sold disponibil", "sold final", "sold cont", "soldul")
_AMOUNT = ("amount", "transactionamount", "transaction amount", "value", "suma", "valoare",
           "suma tranzactie", "valoare tranzactie")
_DEBIT = ("debit", "debit amount", "suma debit", "money out", "paid out", "withdrawal", "iesiri")
_CREDIT = ("credit", "credit amount", "suma credit", "money in", "paid in", "deposit", "intrari")
_CURRENCY = ("currency", "ccy", "currency code", "valuta", "moneda", "valuta cont", "moneda cont")
_DATE = ("date", "bookingdate", "booking date", "timestamp",
         "transaction date", "completed date", "started date", "data", "data tranzactie",
         "data tranzactiei", "data operatiunii", "data operatiei", "data inregistrarii", "posting date",
         "posted date", "date posted", "post date", "process date", "data platii", "data procesarii", "data postarii",
         "data contabilizarii", "data ora", "date time")
#: The day of a payment and the day the bank booked it, as one export names them. The first
#: name of ``_DATE`` is taken, although some payments then fall in the next month.
_TWO_DAYS = (frozenset({"started date", "completed date"}),
             frozenset({"transaction date", "posting date", "posted date", "post date", "date posted", "booking date"}),
             frozenset({"data tranzactie", "data tranzactiei", "data inregistrarii", "data procesarii", "data postarii",
                        "data contabilizarii"}),
             frozenset({"data operatiunii", "data operatiei", "data inregistrarii", "data procesarii", "data contabilizarii"}))
#: A day that is not the day of the transaction, and the day from which it counts for interest,
#: which is taken only when the file has no better one.
_OTHER_DAY = re.compile(r"\b(?:settle|decont|birth|nast|naster|geburt|expir|exp\b|ablauf|valabil|valid|scad|due|emit|issue)")
_VALUE_DAY = re.compile(r"\b(?:valut|value ?date|wert)")
#: Columns of amounts this module does not total, but which show how the file writes them.
_RUNNING = (*_BALANCE, "running balance", "balance after", "balance after transaction", "running bal", "sold contabil",
            "sold dupa tranzactie", "sold dupa operatiune")
_FEE = ("fee", "fees", "fee amount", "total fees", "transaction fee", "commission", "charges",
        "comision", "comisioane", "comision tranzactie", "valoare comision", "suma comision", "taxa", "taxe")
#: Or a column with one of these words in its name, unless it is about something else of the fee.
_FEE_WORDS = frozenset({"fee", "fees", "commission", "charge", "charges", "comision", "comisioane", "comisionul", "taxa", "taxe"})
_NOT_A_FEE = frozenset({"currency", "ccy", "valuta", "moneda", "type", "tip", "account", "cont", "date", "data"})
_OTHER_MONEY = (*_RUNNING, *_FEE)
_CATEGORY = ("category", "type", "merchantcategory", "merchant category", "categorie", "tip",
             "tip tranzactie")
_DEBIT_WORDS, _CREDIT_WORDS = frozenset({"debit", "debitor", "d", "dr", "db"}), frozenset({"credit", "creditor", "c", "cr"})
#: A name with one of these is about the direction, and so is one such as "CdtDbtInd".
_SIGN_WORDS = frozenset({"sign", "semn", "semnul", "sens", "sensul", "plus", "minus", "direction", "directie", "dc", "cd"})
_BOTH_WORDS = re.compile(r"(?:(?:debit|debet|dbit|dbt|dr|db)(?:credit|crdt|cdt|cr)|(?:credit|crdt|cdt|cr)(?:debit|debet|dbit|dbt|dr|db))"
                         r"(?:ind\w*|sign|flag|code|mark|type)?")
#: And beside a balance, one of these.
_SIDE_WORDS = frozenset({"side", "partea", "natura"})
#: The kind of card, account or product is also written Debit or Credit.
_NOT_DIRECTION = frozenset({"card", "cards", "cardul", "cardului", "carduri", "karte", "kreditkarte", "account", "accounts",
                            "cont", "contul", "contului", "conturi", "konto", "product", "products", "produs", "produsul"})
_ACCOUNT_WORDS = frozenset({"account", "accounts", "cont", "contul", "contului", "conturi", "konto"})
#: Numbers that are not the amount of a payment.
_NOT_AMOUNT = frozenset({"curs", "cursul", "rate", "kurs", "exchange", "schimb", "nr", "no", "number", "numar", "cod", "code",
                         "id", "ref", "reference", "referinta", "limit", "limita", "vat", "tva", "points", "puncte",
                         "foreign", "original", "originala", "initiala", *_FEE_WORDS})
_BALANCE_NAME = frozenset({"sold", "soldul", "soldului", "balance", "bal", "saldo"})
#: Such a column says which way each payment went in some exports, and something else in most.
_KIND = ("type", "tip", "transaction type", "tip tranzactie", "tip operatiune", "details", "indicator",
         "balance type", "tip sold")
#: What a cell says when it can only be a side of the ledger or a sign, in any column.
_MARK_OUT = frozenset({"debit", "d", "dr", "db", "dt", "deb", "dbit", "debited", "debitor", "debitoare", "debitare",
                       "overdrawn", "descoperit", "negative", "negativ", "minus", "owed", "owing", "datorat", "datorata",
                       "datorie", "debt", "liability", "pasiv", "debet", "debitat", "soll", "belastung", "lastschrift"})
_MARK_IN = frozenset({"credit", "c", "cr", "ct", "cre", "cred", "crdt", "credited", "creditor", "creditoare",
                      "creditare", "positive", "pozitiv", "plus", "creditat", "haben", "gutschrift"})
#: And what else it may say in a column that is about the direction.
_OUT = _MARK_OUT | {"out", "outgoing", "money out", "paid out", "withdrawal", "iesire", "iesiri", "plata"}
_IN = _MARK_IN | {"in", "incoming", "money in", "paid in", "deposit", "intrare", "intrari", "incasare"}
#: Of these, the ones that are printed on a card or can be a code of something else.
_ALSO_A_KIND = frozenset({"debit", "credit", "debet", "d", "c", "deb", "cre", "cred", "plus", "minus", "x"})
_YES, _NO = frozenset({"yes", "y", "da", "true", "adevarat", "x"}), frozenset({"no", "n", "nu", "false", "fals"})

_STATUS = ("state", "status", "statut", "stare", "transaction status", "transaction state", "payment status",
           "status tranzactie", "stare tranzactie", "starea tranzactiei", "stare operatiune", "status plata")
#: The first letters of what a bank writes on a payment that did not happen, or was undone.
_UNDONE = re.compile(r"\b(?:revert|revers|declin|fail|cancel|reject|refus|refuz|respins|respinge|anulat|esuat|void|expired|"
                     r"expirat|return|returnat|denied|storn|unsuccess|unauthori|neautorizat|not (?:completed|processed|executed|authori[sz]ed)|"
                     r"neprocesat|neexecutat|nefinalizat|nereusit|abandon|blocked|error|eroare|incomplete)")
_WAITING = re.compile(r"\b(?:pending|waiting|processing|in progress|on hold|authori[sz]|unsettled|scheduled|initiated|"
                      r"asteptare|curs|procesare|programat|initiat|rezervat|autorizat|neconfirmat)")
_DONE = re.compile(r"\b(?:complet|settled|booked|posted|cleared|done|success|succes|processed|executed|approved|accepted|"
                   r"paid|confirm|finali[sz]|procesat|executat|efectuat|decontat|inregistrat|aprobat|acceptat|platit|"
                   r"realizat|reusit|ok|final)")
_STATUS_WORDS = frozenset({"status", "statut", "statutul", "state", "stare", "starea", "rezultat", "result"})
#: Free text, where such a word is about the payment and not a status.
_FREE_TEXT = ("description", "descriere", "details", "detalii", "narrative", "memo", "notes", "note", "observatii",
              "explicatii", "explicatie", "payee", "beneficiar", "merchant", "comerciant", "reference", "referinta", "name", "nume")
#: Money that came back, and money that is earned: words that tell the direction of a line.
_CAME_BACK = re.compile(r"\b(?:storn|ramburs|refund|revers|return|retur|chargeback|cashback)")
_EARNED = re.compile(r"\b(?:salar|payroll|wages?|pensi|alocat|venit|income|incasar|dividend)")
#: An account whose balance may be what the owner owes.
_OWED = re.compile(r"\b(?:credit cards?|carduri de credit|card(?:ul)? de credit|loans?|mortgage|overdraft|imprumut\w*|"
                   r"credit ipotecar|credit de nevoi|descoperit de cont|linie de credit|line of credit)\b")

_CODE = r"RON|LEI|EUR|USD|GBP|CHF|HUF|BGN|PLN|CZK|SEK|NOK|DKK|MDL|RSD|TRY|CAD|AUD|JPY|UAH"
_CODE_RE = re.compile(rf"(?<![A-Z])(?:{_CODE})(?![A-Z])")
#: After the bank, each group has a digit, so that the currency written behind the number stays.
_IBAN = re.compile(r"\b[A-Z]{2}\d{2} ?[A-Z0-9]{4}(?: ?(?=[A-Z]*\d)[A-Z0-9]{4})+(?: ?(?=[A-Z]*\d)[A-Z0-9]{1,3})?(?![A-Z0-9])", re.IGNORECASE)
_SYMBOLS = {"€": "EUR", "$": "USD", "£": "GBP"}
_AMOUNT_OF_MONEY = re.compile(rf"(?<![\w.,])(?:(?:\d{{1,6}}|\d[\d., ]*[.,]\d{{1,2}})\s*(?:{_CODE})(?![A-Z])|(?:{_CODE})\s*\d[\d., ]*[.,]\d{{1,2}}(?!\d))")
_CURRENCY_NAMES = {"euro": "EUR", "euros": "EUR", "leu": "RON", "dollar": "USD", "dollars": "USD", "dolari": "USD",
                   "us dollar": "USD", "pound": "GBP", "pounds": "GBP", "pound sterling": "GBP"}
#: A currency column holds one of these or a name above; any other word there means the
#: columns of that line are not where the header says.
_CURRENCY_CODES = """
    AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BRL BSD BTN BWP BYN BZD CAD CDF
    CHF CLP CNH CNY COP CRC CUP CVE CZK DJF DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD GNF GTQ GYD
    HKD HNL HTG HUF IDR ILS INR IQD IRR ISK JMD JOD JPY KES KGS KHR KMF KRW KWD KYD KZT LAK LBP LKR LRD LSL LYD
    MAD MDL MGA MKD MMK MNT MOP MRU MUR MVR MWK MXN MYR MZN NAD NGN NIO NOK NPR NZD OMR PAB PEN PGK PHP PKR PLN
    PYG QAR RON RSD RUB RWF SAR SBD SCR SDG SEK SGD SHP SLE SOS SRD SSP STN SYP SZL THB TJS TMT TND TOP TRY TTD
    TWD TZS UAH UGX USD UYU UZS VES VND VUV WST XAF XAG XAU XCD XOF XPF YER ZAR ZMW
    BTC ETH LTC XRP SOL ADA DOGE USDC USDT"""
_CURRENCIES = frozenset(_CURRENCY_CODES.split())
_CURRENCY_WORDS = frozenset({"moneda", "valuta", "currency", "wahrung"})
#: A line with one of these names a currency that need not be the one of the account.
_RATE_OR_LIMIT = frozenset({"curs", "cursul", "rate", "kurs", "exchange", "schimb", "limit", "limita"})

#: A closing line of an export is made of these words, digits and a currency, nothing else:
#: "Total 2 tranzacții", "Sold final la 31.12.2026", but not "Total Energies" or "Total economii".
_TOTAL_WORDS = frozenset({"total", "totals", "totaluri", "totalul", "totala", "subtotal", "rulaj", "rulaje"})
_CARD_WORDS = frozenset({"card", "cards", "cardul", "carduri"})
#: The next word of a well-known shop, not of a total.
_TOTAL_SHOPS = frozenset({"energies", "energy", "energie", "wine", "wines", "tools", "sport", "sports", "fitness", "oil",
                          "gaz", "petrol", "france", "romania"})
_BALANCE_WORDS = frozenset({"sold", "solduri", "balance"})
_BALANCE_KINDS = frozenset({"opening", "beginning", "closing", "initial", "final", "precedent", "anterior", "reportat",
                            "previous", "forward", "starting", "ending", "curent", "current", "disponibil",
                            "available", "contabil"})
#: What an accounts export says beside a balance without saying that it is owed.
_PLAIN_WORDS = _ACCOUNT_WORDS | _BALANCE_NAME | _BALANCE_KINDS | {
    "economii", "savings", "checking", "depozit", "activ", "active", "personal", "de", "in"}
#: A line between payments that has only these beside a currency starts the part of another account.
_CAPTION_WORDS = _PLAIN_WORDS | _CURRENCY_WORDS | {"extras", "iban", "statement", "nr", "of", "no", "number"}
#: A column named only with these holds other money of the same account, or a rate on it.
_SAME_ACCOUNT = _BALANCE_KINDS | {
    "blocat", "blocata", "blocate", "blocked", "held", "hold", "reserved", "rezervat", "rezervata", "descoperit", "overdraft",
    "dobanda", "dobanzii", "interest", "rulaj", "turnover", "cashback"}
_SAME_ACCOUNT_BESIDE = _SAME_ACCOUNT | _BALANCE_NAME | _ACCOUNT_WORDS | {
    "suma", "sume", "sumele", "valoare", "amount", "funds", "fonduri", "rata", "de", "in", "of", "on", "zi", "luna", "credit"}
_SUMMARY_WORDS = _TOTAL_WORDS | _BALANCE_WORDS | _BALANCE_KINDS | _CARD_WORDS | {
    "general", "generala", "grand", "overall", "net", "all", "toate", "account", "accounts", "cont", "conturi",
    "transactions", "tranzactii", "debit", "credit", "debitor", "creditor", "amount", "suma", "sume", "brought",
    "carried", "period", "perioada", "la", "din", "de", "data", "pe", "on", "at", "of", "as", "for", "the", "in",
    "day", "daily", "week", "weekly", "month", "monthly", "year", "yearly", "zi", "ziua", "zilei", "zilnic", "saptamana",
    "saptamanii", "luna", "lunii", "lunar", "an", "anul", "anului", "to", "date", "and", "si", "page", "pagina", "file",
    "sum", "operatiuni", "intrari", "iesiri", "incasari", "plati", "cheltuieli", "venituri", "income", "spending",
    "expenses", "payments", "deposits", "withdrawals", "statement", "extras",
    "january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november",
    "december", "ianuarie", "februarie", "martie", "aprilie", "mai", "iunie", "iulie", "septembrie", "octombrie",
    "noiembrie", "decembrie", "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec"}

#: By the first three letters, English and Romanian.
_MONTHS = {"jan": 1, "ian": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "mai": 5, "jun": 6, "iun": 6, "jul": 7,
           "iul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "noi": 11, "dec": 12}


class BankFileError(ValueError):
    """The export cannot be read; ``str(error)`` says which file, and which column or line."""


def fold(text: object) -> str:
    """Lower-case words without diacritics or punctuation, as column names are compared."""
    return _folded(str(text or ""))


@lru_cache(maxsize=20000)
def _folded(text: str) -> str:
    plain = "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^a-z0-9]+", " ", plain.lower()).split())


def label(text: object, limit: int = 40) -> str:
    """A cell shown to a person or a model: one line, no control characters, bounded."""
    clean = "".join(c if c.isprintable() else " " for c in str(text or ""))
    return " ".join(clean.split())[:limit]


# ── amounts ──────────────────────────────────────────────────────────────────

def _bare(text: object) -> tuple[str, bool]:
    """The digits and separators of an amount, and whether it is negative."""
    raw = str(text).strip().upper().replace("\u2212", "-").replace("\u2013", "-")
    raw = _CODE_RE.sub("", raw)
    raw = re.sub(r"[\s\u00a0\u202f'\u2019€$£]", "", raw)
    negative = False
    if raw.startswith("(") and raw.endswith(")"):
        raw, negative = raw[1:-1], True
    if raw[:1] in {"-", "+"}:
        negative, raw = negative or raw[0] == "-", raw[1:]
    elif raw[-1:] in {"-", "+"}:
        negative, raw = negative or raw[-1] == "-", raw[:-1]
    if not re.fullmatch(r"[0-9.,]*[0-9]", raw, re.ASCII):
        raise ValueError("not an amount")
    return raw, negative


def _grouped(digits: str, mark: str) -> bool:
    return re.fullmatch(rf"[1-9]\d{{0,2}}(?:{re.escape(mark)}\d{{3}})+", digits, re.ASCII) is not None


def _decimal_mark(digits: str) -> str | None:
    """The decimal mark this amount uses: ``"."``, ``","``, ``""`` when it has no mark at
    all, or None when it can be read two ways (``1.234``)."""
    dot, comma = digits.count("."), digits.count(",")
    if not dot and not comma:
        return ""
    if dot and comma:
        mark = "." if digits.rfind(".") > digits.rfind(",") else ","
        other = "," if mark == "." else "."
        whole, _, _ = digits.rpartition(mark)
        if digits.count(mark) == 1 and _grouped(whole, other):
            return mark
        raise ValueError("not an amount")
    mark = "." if dot else ","
    if dot + comma > 1:
        if not _grouped(digits, mark):
            raise ValueError("not an amount")
        return "," if mark == "." else "."
    return None if _grouped(digits, mark) else mark


def parse_amount(text: object, decimal: str | None = None) -> float:
    """One amount as a number; ValueError when it is not one, or can be read two ways and
    *decimal* (the mark the rest of the file uses) does not settle it."""
    digits, negative = _bare(text)
    mark = _decimal_mark(digits)
    if mark is None:
        if decimal not in {".", ","}:
            raise ValueError("ambiguous amount")
        mark = decimal
    if mark:
        digits = digits.replace("," if mark == "." else ".", "").replace(mark, ".")
    value = float(digits)
    if not math.isfinite(value):
        raise ValueError("not an amount")
    return -value if negative else value


def decimal_convention(cells) -> str | None:
    """The one decimal mark the readable amounts of a file agree on, else None."""
    marks = set()
    for cell in cells:
        try:
            marks.add(_decimal_mark(_bare(cell)[0]))
        except ValueError:
            continue
    marks -= {None, ""}
    return marks.pop() if len(marks) == 1 else None


def currency_of(text: object) -> str:
    raw = str(text or "").strip().upper()
    found = _CODE_RE.search(raw)
    code = found.group(0) if found else next((c for s, c in _SYMBOLS.items() if s in raw), "")
    return "RON" if code == "LEI" else code


# ── dates ────────────────────────────────────────────────────────────────────

_SLASHED = re.compile(r"\s*(\d{1,2})([./-])(\d{1,2})\2(\d{4}|\d{2})(?!\d)")


def date_order(cells, *, day_first: bool = False, now: datetime | None = None) -> bool | None:
    """Whether a column's ``12/01/2026`` dates are written month first. None when nothing
    settles it, ValueError when the column holds both orders.

    A day above 12 settles it. Failing that, *day_first* (the file is written the way
    day-first countries write) or an order that puts transactions in the future, unless
    the two disagree.
    """
    found = [m for m in (_SLASHED.match(str(cell or "")) for cell in cells) if m]
    pairs = [(int(m[1]), int(m[3]), int(m[4]) + (2000 if len(m[4]) == 2 else 0)) for m in found]
    days_first = any(a > 12 for a, _b, _year in pairs)
    months_first = any(b > 12 for _a, b, _year in pairs)
    if days_first and months_first:
        raise ValueError("both orders")
    if days_first or months_first or all(a == b for a, b, _year in pairs):
        return months_first
    limit = (now or owner_clock.at()) + timedelta(days=31)
    as_days = any((year, b, a) > (limit.year, limit.month, limit.day) for a, b, year in pairs)
    as_months = any((year, a, b) > (limit.year, limit.month, limit.day) for a, b, year in pairs)
    if day_first or all(m[2] == "." for m in found):
        return None if as_days and not as_months else False
    return as_days if as_days != as_months else None


def _written(cell: str) -> str:
    """The way a date is written: ``y-``, ``d./4``, ... or ``word`` with the month's name."""
    found = _SLASHED.match(cell)
    if found:
        return f"d{found[2]}{len(found[4])}"
    found = re.match(r"\s*\d{4}([./-])", cell)
    return f"y{found[1]}" if found else "digits" if cell.strip()[:8].isdigit() else "word"


def _named_month(text: str) -> datetime | None:
    """``1 decembrie 2026``, ``02-Dec-2026`` or ``Dec 2, 2026``."""
    words = fold(text).split()[:3]
    if len(words) < 3 or not re.fullmatch(r"\d{4}|\d{2}", words[2], re.ASCII):
        return None
    day, month = (words[1], words[0]) if words[1].isdigit() else (words[0], words[1])
    if not day.isdigit() or month[:3] not in _MONTHS:
        return None
    try:
        return datetime(int(words[2]) + (2000 if len(words[2]) == 2 else 0), _MONTHS[month[:3]], int(day))
    except ValueError:
        return None


def parse_date(value: object, *, us: bool = False) -> datetime | None:
    """Best-effort date of a transaction row; None if unparseable."""
    return _parsed(str(value or "").strip(), us)


@lru_cache(maxsize=20000)
def _parsed(text: str, us: bool) -> datetime | None:
    if not text or not any(c.isdigit() for c in text):
        return None
    try:
        return datetime.fromisoformat(text).replace(tzinfo=None)
    except ValueError:
        pass
    day = re.split(r"[T ]", text, maxsplit=1)[0]
    parts = re.fullmatch(r"(\d{4})([./-])(\d{1,2})\2(\d{1,2})", day, re.ASCII)
    if parts:
        tries = [(int(parts[1]), int(parts[3]), int(parts[4]))]
    else:
        parts = re.fullmatch(r"(\d{1,2})([./-])(\d{1,2})\2(\d{4}|\d{2})", day, re.ASCII)
        if not parts:
            return _named_month(text)
        year, first, second = int(parts[4]) + (2000 if len(parts[4]) == 2 else 0), int(parts[1]), int(parts[3])
        tries = [(year, second, first), (year, first, second)]
        if us:
            tries.reverse()
    for year, month, number in tries:
        try:
            return datetime(year, month, number)
        except ValueError:
            continue
    return None


# ── the file ─────────────────────────────────────────────────────────────────

def clean_path(raw: object) -> Path:
    """The path as typed in Settings: surrounding quotes and ``~`` are allowed."""
    return Path(str(raw or "").strip().strip("\"'")).expanduser()


def signature(raw: object) -> tuple | None:
    """What tells one version of the file from the next, or None when it is not there."""
    path = clean_path(raw)
    try:
        info = path.stat()
        return str(path), info.st_mtime_ns, info.st_size, path.is_file()
    except (OSError, ValueError):
        return None


def _text(path: Path) -> str:
    name = path.name or str(path)
    try:
        if not path.exists():
            raise BankFileError(f"the file {name} was not found")
        if not path.is_file():
            raise BankFileError(f"{name} is not a file")
        with path.open("rb") as handle:
            data = handle.read(MAX_BYTES + 1)
    except (OSError, ValueError) as exc:
        if isinstance(exc, BankFileError):
            raise
        raise BankFileError(f"the file {name} could not be opened") from exc
    if len(data) > MAX_BYTES:
        raise BankFileError(f"the file {name} is larger than {MAX_BYTES // (1024 * 1024)} MB")
    if data[:4] == b"PK\x03\x04" or data[:4] == b"\xd0\xcf\x11\xe0":
        raise BankFileError(f"{name} is an Excel workbook; save it from Excel as CSV")
    encodings = ("utf-16",) if data[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig", "cp1250", "latin-1")
    for encoding in encodings:
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise BankFileError(f"the file {name} is not a text file")
    if "\x00" in text:
        raise BankFileError(f"the file {name} is not a text file")
    if not text.strip():
        raise BankFileError(f"the file {name} is empty")
    return text


@lru_cache(maxsize=2000)
def _bare_name(title: str) -> str:
    return fold(_CODE_RE.sub("", title.upper()))


def _called(names: list[str], wanted: tuple[str, ...]) -> list[int]:
    """Every column with one of the wanted names; ``Sold (EUR)`` matches ``sold``."""
    return [at for at, title in enumerate(names) if _bare_name(title) in wanted]


def _column(names: list[str], wanted: tuple[str, ...]) -> int | None:
    """The first of the wanted names, in the order wanted."""
    found = _called(names, wanted)
    return min(found, key=lambda at: wanted.index(_bare_name(names[at]))) if found else None


def _named(header: list[str], at: int) -> str:
    return f'"{label(header[at])}" column' if header[at].strip() else f"unnamed column {at + 1}"


def _about_balance(header: list[str], at: int) -> bool:
    """Whether a column says something about the balance: by its name, or as the column
    without a name after it."""
    if not header[at].strip():
        return at > 0 and bool(_called(header[at - 1:at], _RUNNING))
    return bool(set(fold(header[at]).split()) & _BALANCE_NAME)


def _about_direction(title: str) -> bool:
    words = set(fold(title).split())
    return bool(("+" in title and "-" in title) or words & _SIGN_WORDS or (words & _DEBIT_WORDS and words & _CREDIT_WORDS)
                or any(_BOTH_WORDS.fullmatch(word) for word in words))


def _ledger(header: list[str], side: str) -> list[int]:
    """The columns whose name is a word for debit (*side* "out") or for credit ("in")."""
    return [at for at, title in enumerate(header) if _bare_name(title) in (_DEBIT if side == "out" else _CREDIT)
            or _mark(title) == side and not _about_balance(header, at)]


def _side_of(header: list[str], rows: list, at: int):
    """``side(cell)`` for one column. A lone dash is a minus only in a column of signs; in
    any other it is how some banks print an empty cell."""
    before_amount = not header[at].strip() and bool(_called(header[at + 1:at + 2], (*_BALANCE, *_AMOUNT)))
    signs = (before_amount or ("+" in header[at] and "-" in header[at]) or bool(set(fold(header[at]).split()) & _SIGN_WORDS)
             or any(cells[at].strip() == "+" for _, cells in rows))

    def side(cell: str) -> str:
        mark = cell.strip()
        if signs and mark in {"+", "-", "\u2212", "\u2013"}:
            return "in" if mark == "+" else "out"
        return _side(cell)
    return side


def _side(cell: str) -> str:
    """``"out"`` or ``"in"`` for what a cell of a debit/credit column says, else ``""``."""
    words = fold(cell)
    return "out" if words in _OUT else "in" if words in _IN else _mark(cell)


def _mark(cell: str) -> str:
    """The same for a cell of any column: only words that name a side of the ledger, alone
    or with the balance (``Sold debitor``, ``D - Debit``), so not ``Visa Debit``."""
    words = set(fold(cell).split()) - _BALANCE_NAME
    if not words:
        return ""
    return "out" if words <= _MARK_OUT else "in" if words <= _MARK_IN else ""


def _blank(cell: str) -> bool:
    """An empty cell, or the dash some banks print in one."""
    return not cell.strip(" -\u2013\u2014\u2212\u00a0\t")


# ── what the cells of a column are ───────────────────────────────────────────

def _numeric(cells: list[str]) -> float:
    """How many of the cells that are not blank are amounts, from 0 to 1."""
    filled = [cell for cell in cells if not _blank(cell)]
    good = 0
    for cell in filled:
        try:
            _decimal_mark(_bare(cell)[0])
            good += 1
        except ValueError:
            continue
    return good / len(filled) if filled else 0.0


def _whole(cells: list[str]) -> bool:
    """Whether a column holds only whole numbers without a sign, as references do."""
    return all(re.fullmatch(r"\s*\d+\s*", cell) for cell in cells if not _blank(cell))


def _plain(cell: str, decimal: str | None) -> float | None:
    try:
        return parse_amount(cell, decimal)
    except ValueError:
        return None


def _currency_code(cell: str) -> str:
    stated = label(cell).upper()
    return "RON" if stated == "LEI" else stated if stated in _CURRENCIES else _CURRENCY_NAMES.get(fold(stated), "")


def _currency_column(name: str, header: list[str], rows: list, skip: set[int]) -> int | None:
    """The column that names the currency: by its name, or because every cell is one. Two
    that differ refuse the file."""
    known, likely = [], []
    for at, title in enumerate(header):
        cells = [cells[at] for _, cells in rows if cells[at].strip()]
        if at in skip or not cells or set(fold(title).split()) & {
                "original", "originala", "foreign", "initiala", *_FEE_WORDS}:
            continue
        if _bare_name(title) in _CURRENCY:
            known.append(at)
        elif all(_currency_code(cell) for cell in cells):
            likely.append(at)
    found = known or likely
    for at in found[1:]:
        for line, cells in rows:
            if _currency(cells[at], name, line, header[at]) != _currency(cells[found[0]], name, line, header[found[0]]):
                raise BankFileError(f"{name}, line {line}: the {_named(header, found[0])} and the {_named(header, at)} do not "
                                    "name the same currency; export the file with only the currency of the amounts")
    return found[0] if found else None


def _currency(cell: str, name: str, line: int, column: str) -> str:
    """The currency a currency column states, "" when it is empty."""
    if not label(cell):
        return ""
    code = _currency_code(cell) or currency_of(label(cell))
    if not code:
        raise BankFileError(f'{name}, line {line}: the "{label(column)}" column does not hold a currency')
    return code


def _currency_at(name: str, line: int, header: list[str], cells: list[str], at: int, currency_at: int | None) -> str:
    """The currency of one amount: from its own column, its cell or the name of the amount's
    column, which must not say different things."""
    stated = _currency(cells[currency_at], name, line, header[currency_at]) if currency_at is not None else ""
    for other, where in ((currency_of(cells[at]), "amount"), (currency_of(header[at]), "column name")):
        if stated and other and other != stated:
            raise BankFileError(f"{name}, line {line}: the {where} in the {_named(header, at)} says {other} and another place says "
                                f"{stated}; export the file with only the currency of the amounts")
        stated = stated or other
    return stated


def _account_code(text: str) -> str:
    """The currency of a text that says nothing but the account, its number and one currency,
    also as a word or a symbol: ``Cont in euro``, ``Cont curent €``, ``Moneda: Euro``."""
    text = _IBAN.sub(" ", text)
    for symbol, code in _SYMBOLS.items():
        text = text.replace(symbol, f" {code} ")
    if re.search(r"\d", text) and not set(fold(text).split()) & (_ACCOUNT_WORDS | _BALANCE_NAME):
        return ""                           # ``50 euro`` is an amount
    codes = set()
    for word in re.findall(r"[^\W\d_]+", text):
        if fold(word) in _CURRENCY_NAMES or _CODE_RE.fullmatch(word.upper()):   # not every code: ADA is also a person
            codes.add(_currency_code(word))
        elif fold(word) not in _CAPTION_WORDS:
            return ""
    return codes.pop() if len(codes) == 1 else ""


def _whose_currency(name: str, header: list[str], currency_at: int | None, used: list[int], amounts: list, others: dict,
                    rows: list) -> None:
    """Refuse a file whose currency column may be about another column of amounts than the *used*
    ones (``Suma;Suma valuta;Valuta``), because 509 lei would be shown as 509 euros. *others* holds
    the values of the columns that are not used, and *amounts* has ``(amount, currency)`` for each line.
    The column nearer to the currency owns it unless a line shows otherwise; whole numbers beside
    amounts with decimals are references."""
    if currency_at is None:
        return
    named = set(fold(header[currency_at]).split()) - {w for at in used for w in fold(header[at]).split()} - {"de", "in", "of", "the"}
    for at, values in others.items():
        words = set(fold(header[at]).split())
        if words & _SAME_ACCOUNT and words <= _SAME_ACCOUNT_BESIDE:
            continue
        same = {code for v, (a, code) in zip(values, amounts, strict=True) if v and a and abs(abs(v) - abs(a)) < 0.005}
        differ = {code for v, (a, code) in zip(values, amounts, strict=True) if v and a and abs(abs(v) - abs(a)) >= 0.005}
        nearer = abs(at - currency_at) < min(abs(c - currency_at) for c in used)
        reference = _whole([cells[at] for _, cells in rows]) and not all(_whole([cells[c] for _, cells in rows]) for c in used)
        if differ and not currency_of(header[at]) and (
                named & words or nearer and not same & differ and (same or not reference)):
            raise BankFileError(f"{name}: the {_named(header, currency_at)} may be the currency of the {_named(header, at)} and not "
                                f"of the {_named(header, used[0])}; export the file with only one of these amounts and its currency")


def _stated_above(lines: list[list[str]]) -> str:
    """The one currency that lines of text state (``Moneda cont;EUR``, ``Extras de cont -
    EUR``), "" when there is none or more than one."""
    sure, likely = set(), set()
    for cells in lines:
        words = set(fold(" ".join(cells)).split())
        if words & _RATE_OR_LIMIT:
            continue
        about = words & _CURRENCY_WORDS
        if not about and not words & _BALANCE_NAME and any(_AMOUNT_OF_MONEY.search(cell.upper()) for cell in cells):
            continue                        # a fee or one purchase, which can be in another currency
        for cell in (re.sub(r"\blei\b", "LEI", cell) for cell in cells):
            alone = {_account_code(cell)} - {""}
            found = alone or set(_CODE_RE.findall(cell.upper() if about else cell))
            if about:
                sure |= found
            elif alone or _currency_code(cell) in found or re.search(rf"(?<![A-Z])(?:{_CODE})\W*(?:[A-Z]{{2}}\d[\w ]*|\d+)?\W*$", cell):
                likely |= found
    codes = {"RON" if code == "LEI" else code for code in sure or likely}
    return codes.pop() if len(codes) == 1 else ""


def _status_columns(name: str, header: list[str], rows: list, taken: set[int]) -> list[int]:
    """The columns that say whether a payment went through. One with a word this reader does
    not know, or one that looks like it under another name, refuses the file: a payment that
    did not happen would be counted, or one that did would be left out."""
    known, silent = [], []
    for at, title in enumerate(header):
        if at in taken:
            continue
        cells = [(line, cells[at]) for line, cells in rows if len(fold(cells[at])) > 2]    # "CA" is where the shop is
        strange = next(((line, cell) for line, cell in cells
                        if not any(says.search(fold(cell)) for says in (_UNDONE, _WAITING, _DONE))), None)
        if _bare_name(title) in _STATUS or set(fold(title).split()) & _STATUS_WORDS:
            if strange is None:
                known.append(at)
            else:
                silent.append((at, *strange))
        elif cells and strange is None and any(_UNDONE.search(fold(cell)) for _, cell in cells):
            if _bare_name(title) in (*_FREE_TEXT, *_CATEGORY, *_KIND) and (
                    all(_UNDONE.search(fold(cell)) for _, cell in cells) or any(len(fold(cell).split()) > 2 for _, cell in cells)):
                continue                    # what was paid for, or the kind of transaction
            raise BankFileError(f"{name}: the {_named(header, at)} may say that some payments did not go through; name that "
                                'column "Status" if it does, or export the file without it')
    for at, line, cell in silent:
        others = [fold(cells[at]) for _, cells in rows]
        if known and not any(says.search(cell) for cell in others for says in (_UNDONE, _WAITING, _DONE)):
            continue                        # another column is the status, and this one is about something else
        raise BankFileError(f'{name}, line {line}: the {_named(header, at)} says {_word(cell)}, and it is not known '
                            "whether that payment went through; export only completed payments, or without that column")
    return known


def _fee_column(header: list[str], numbers: list[int]) -> int | None:
    return next((at for at in numbers if _bare_name(header[at]) in _FEE or (
        set(fold(header[at]).split()) & _FEE_WORDS and not set(fold(header[at]).split()) & _NOT_A_FEE)), None)


# ── lines and header ─────────────────────────────────────────────────────────

def _rows(text: str, delimiter: str, *, strict: bool = False):
    """``(line number, cells)`` for each row, read as it is asked for."""
    first, _, rest = text.partition("\n")
    skipped = 0
    if re.fullmatch(r"\s*sep=.?\s*", first, re.IGNORECASE):    # Excel's own hint
        text, skipped = rest, 1
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=strict)
    for row in reader:
        yield reader.line_num + skipped, row


@lru_cache(maxsize=20000)
def _summary(cell: str) -> str:
    """What a label with a total in it can be. ``"sum"``: only a closing or an opening line
    (``Sold final``, ``Rulaj zi``, ``Total 5 tranzactii``, ``Subtotal alimente``).
    ``"total"``: a bare ``Total``, also the name of a shop. ``"named"``: a total of something
    or a shop (``Total alimente``). ``"shop"``: ``Total Energies``. ``""`` for the rest."""
    said = [w for w in fold(_CODE_RE.sub("", str(cell).upper())).split() if not w.isdigit()]
    words = set(said)
    if words == {"total"}:
        return "total"
    if said[:1] and (said[0] in {"subtotal", "rulaj", "rulaje"} or said[:2] == ["sub", "total"]):
        return "sum"
    if words and words <= _SUMMARY_WORDS:
        carried = bool(words & {"brought", "carried"}) and "forward" in words
        if carried or words & _TOTAL_WORDS or (words & _BALANCE_WORDS and not words & _CARD_WORDS):
            return "sum"
    if words & _TOTAL_WORDS:
        return "shop" if words & _TOTAL_SHOPS else "named"
    return ""


def _number_cell(cell: str) -> bool:
    return not _blank(cell) and _numeric([cell]) == 1.0


@lru_cache(maxsize=20000)
def _date_cell(cell: str) -> bool:
    return re.match(r"\s*(?:\d{4}|\d{1,2}[./ -]|[^\W\d]{3,}\.? \d)", cell) is not None and parse_date(cell) is not None


def _titles(cells: list[str]) -> bool:
    """Whether a line can be the column names: two or more, none an amount or a date."""
    filled = [cell for cell in cells if cell.strip()]
    return len(filled) > 1 and not any(_number_cell(cell) or _date_cell(cell) for cell in filled)


@dataclass
class _Table:
    name: str
    header: list[str]
    rows: list                      # (line number, cells) under the header, blank ones left out
    delimiter: str
    above: list[list[str]]          # the lines over the header


def _table(raw_path: object, *, dated: bool, required: list[tuple[str, tuple[str, ...]]]) -> _Table:
    """The table of an export. With *dated*, the header is the line of text whose following
    lines have a date and a number in the same places, whatever its names are. Without, or
    when there is no such line, it is the line with the *required* names."""
    path = clean_path(raw_path)
    name = path.name or str(path)
    text = _text(path)
    best = None
    for delimiter in _DELIMITERS:
        try:
            top = list(itertools.islice(_rows(text, delimiter), _HEADER_SEARCH + 200))
        except csv.Error:
            continue                        # not this separator
        titled = [at for at, (_line, cells) in enumerate(top[:_HEADER_SEARCH]) if _titles(cells)]
        for at in titled if dated else []:
            score = _fits(top, at)
            if score and (best is None or score > best[0]):
                best = (score, top[at][1], delimiter, at + 1)
    missing: list[str] = []
    if best is None:
        for delimiter in _DELIMITERS:
            try:
                top = list(itertools.islice(_rows(text, delimiter), _HEADER_SEARCH))
            except csv.Error:
                continue
            for at, (_line, cells) in enumerate(top):
                found = [bool(_called(cells, names)) for _, names in required]
                if not any(found) or not _titles(cells):
                    continue
                score = (sum(found), sum(bool(c.strip()) for c in cells), -at)
                if best is None or score > best[0]:
                    best = (score, cells, delimiter, at + 1)
                    missing = [title for (title, _), present in zip(required, found, strict=True) if not present]
    if best is None:
        wanted = " and ".join(f'"{title}"' for title, _ in required)
        raise BankFileError(f"{name} has no line with the column names {wanted}; give its columns these names, in a line "
                            "above the data")
    if missing:
        raise BankFileError(f'{name} has no "{missing[0]}" column; give the right column that name')
    _score, header, delimiter, start = best
    return _Table(name, header, _body(name, text, delimiter, header, start), delimiter,
                  [cells for _, cells in itertools.islice(_rows(text, delimiter), start - 1)])


def _fits(top: list, at: int) -> tuple | None:
    """How well a line of text is the header of the lines after it: how many have a date and
    a number where the first one has, then how many of its cells have a name."""
    title = top[at][1]
    places = None
    fits = named = 0
    for _line, cells in top[at + 1:]:
        cells = cells[:len(title)]
        days = {i for i, cell in enumerate(cells) if _date_cell(cell)}
        numbers = {i for i, cell in enumerate(cells) if i not in days and _number_cell(cell)}
        if places is None and days and numbers:
            places = days, numbers
            named = sum(bool(cell.strip() and title[i].strip()) for i, cell in enumerate(cells))
        fits += places is not None and bool(places[0] & days and places[1] & numbers)
    return (fits, named, at) if named > 1 else None


def _body(name: str, text: str, delimiter: str, header: list[str], start: int) -> list:
    try:
        rows = itertools.islice(_rows(text, delimiter), start, None)
        titles = [c.strip() for c in header]        # printed again on each page by some banks
        body = [(line, cells) for line, cells in rows
                if any(c.strip() for c in cells) and [c.strip() for c in cells] != titles]
        try:
            for _ in _rows(text, delimiter, strict=True):
                pass
        except csv.Error as exc:
            if "unexpected end" in str(exc):    # an open quote swallowed the lines after it
                raise
    except csv.Error as exc:
        raise BankFileError(f"{name} is not a readable CSV file: a quote is not closed or a cell is too long") from exc
    # Some exporters end lines with a separator the header lacks. In a comma file, on some lines
    # only, it is a cell that was split, and the amounts are not under their own names.
    widths = {len(cells) - len(header) for _, cells in body if len(cells) >= len(header)}
    for line, cells in body:
        if any(c.strip() for c in cells[len(header):]) or (
                delimiter == "," and len(cells) > len(header) and len(widths) > 1):
            raise BankFileError(f"{name}, line {line} has more columns than the header; "
                                "put quotes around amounts that contain the separator")
    return [(line, cells[:len(header)] + [""] * (len(header) - len(cells))) for line, cells in body]


def _split_amount_check(name: str, header: list[str], rows: list, delimiter: str, money: list[int]):
    """``check(line, cells)`` refusing a line of a comma file where an amount may have been
    cut at its own comma: ``12450,32`` without quotes reads as 12450 and a next cell of 32."""
    if delimiter != ",":
        return lambda line, cells: None
    amounts = set(money) | set(_called(header, (*_BALANCE, *_AMOUNT, *_DEBIT, *_CREDIT, *_OTHER_MONEY)))
    point = ungrouped = False
    for _, cells in rows:
        for at in amounts:
            try:
                digits = _bare(cells[at])[0]
                mark = _decimal_mark(digits)
            except ValueError:
                continue
            point = point or mark == "."
            ungrouped = ungrouped or re.match(r"\d{4}", digits) is not None

    def check(line: int, cells: list[str]) -> None:
        for at in money:
            following = cells[at + 1].strip() if at + 1 < len(cells) else ""
            if not following or following[0] in "-+(\u2212\u2013":
                continue
            try:
                digits, rest = _bare(cells[at])[0], _bare(following)[0]
                if "," in digits or _decimal_mark(digits) == ".":
                    continue                # it was in quotes, or has its decimals
            except ValueError:
                continue
            decimals = re.fullmatch(r"\d{1,2}", rest) and not (point and at + 1 in amounts)
            thousands = (re.fullmatch(r"\d{3}(?:\.\d+)?", rest) and re.fullmatch(r"\d{1,3}", digits)
                         and not ungrouped)
            if decimals or thousands:
                raise BankFileError(
                    f'{name}, line {line}: the {_named(header, at)} can be read two ways, because a comma '
                    "separates the columns and may also be inside the amount; export the file with semicolons "
                    "between the columns, or with amounts such as 45.90")
    return check


def _amount(cell: str, decimal: str | None, name: str, line: int, column: str) -> float:
    try:
        return parse_amount(cell, decimal)
    except ValueError as exc:
        why = ("can be read two ways (thousands or decimals); export it with two decimals"
               if str(exc) == "ambiguous amount" else "is not a readable amount")
        raise BankFileError(f"{name}, line {line}: the {column} {why}") from None


def _sentence(text: str) -> str:
    return text[:1].upper() + text[1:]


def _word(cell: str) -> str:
    """An unknown word in quotes, for a reason that is shown in chat; not a number or a long text."""
    found = label(cell, 21)
    return f'"{found}"' if len(found) < 21 and not any(c.isdigit() for c in found) else "something else"


def _lines(count: int, what: str) -> str:
    return f"{count} line{'' if count == 1 else 's'} {what}"


# ── the ways a file can be read, and the one decision ────────────────────────

@dataclass(frozen=True)
class _Reading:
    """One way to read the amounts of a file, with what it gives on each line."""

    said: str                       # which columns, and how: shown when two readings differ
    columns: tuple[int, ...]
    values: tuple                   # an amount for each line; None where the line has none
    rank: int = 0                   # 0: every column by its name, 1: one of two, 2: only by its cells
    settled: bool = False           # a running balance follows it, up and down
    doubt: str = ""                 # why it must not be used alone
    note: str = ""
    both_signs: str = ""            # the column whose amounts with a minus can be read two ways


def _decide(name: str, readings: list[_Reading], remedy: str) -> _Reading:
    """The one reading of the amounts, for transactions and balances alike. One that a running
    balance settles beats the rest, then the one whose columns are known by name. Two that are
    left and differ on any line refuse the file, and so does one that has a doubt."""
    left = [r for r in readings if r.settled] or readings
    left = [r for r in left if r.rank == min(r.rank for r in left)]
    first = min(left, key=lambda r: bool(r.doubt))
    for other in left:
        if other.values != first.values and other.columns == first.columns:
            raise BankFileError(f"{name}: {first.both_signs} has amounts with a minus, and nothing shows whether these are the "
                                "ones that came back; export the file with a running balance, or with only one column of "
                                "amounts, with signs")
        if other.values != first.values:
            raise BankFileError(f"{name} can be read two ways, by {first.said} or by {other.said}, and they give "
                                f"different amounts; {remedy}")
    if first.doubt:                         # a balance cannot show the first line's direction
        raise BankFileError(f"{name}: {first.doubt}")
    return first


@dataclass(frozen=True)
class _Followed:
    """What the columns that behave like a running balance say about one reading."""

    status: str = ""                # "settled", "agrees", "against" or "" when there is none
    balances: tuple[int, ...] = ()
    fee: int | None = None          # the column the bank also took off the balance
    whole: bool = False             # every step is explained


def _follow(values: tuple, columns: dict[int, list], order: int | None) -> _Followed:
    """Check a reading against the columns of numbers. One where most of the steps from
    line to line are the amount of that line, up or down, is a running balance, whatever it
    is called. *order* is -1 when the oldest line is first, 1 when it is last."""
    found: dict[int, tuple] = {}
    # A fee is less than the amount it is for and always has the same sign, unlike a balance.
    costs = [c for c, x in columns.items() if any(x) and len({v > 0 for v in x if v}) == 1
             and all(not v or abs(v) < abs(a or 0.0) for v, a in zip(x, values, strict=True))]
    for at, running in columns.items():
        best = None
        for step in (-1, 1):
            moves = [(i, running[i] - running[i + step]) for i, amount in enumerate(values)
                     if amount and 0 <= i + step < len(values) and running[i] is not None and running[i + step] is not None]
            if all(abs(moved) < 0.005 or abs(abs(moved) - 1) < 0.005 for _, moved in moves):     # a line number
                continue
            for fee, taken in ((None, None), *((c, columns[c]) for c in costs if c != at)):
                agree = against = charged = 0
                ways = set()
                for seen, (i, moved) in enumerate(moves):
                    cost = abs((taken[i] if taken else 0.0) or 0.0)
                    if abs(moved - values[i] + cost) < 0.005:
                        agree += 1
                        charged += bool(cost)
                        ways.add(values[i] > 0)
                    elif abs(moved + values[i] + cost) < 0.005:
                        against += 1
                    elif seen > 60 and (agree + against) * 4 < seen:
                        break                   # not a balance; a long file is not read to its end for it
                if (agree + against) * 2 <= len(moves) or (taken and not charged):
                    continue
                score = (agree + against, step == order, fee is None)
                result = (against, agree == len(moves) and len(ways) == 2, fee, agree + against == len(moves))
                if best is None or score > best[0]:
                    best = (score, [result])
                elif score == best[0]:
                    best[1].append(result)
        if best:
            against, settled, fee, whole = min(best[1], key=lambda r: (bool(r[0]), not r[1]))
            settled = settled and all(r[1] for r in best[1])        # whichever line is the oldest
            found[at] = ("against" if against else "settled" if settled else "agrees", fee, whole, best[0][0])
    if not found:
        return _Followed()
    says = {way[0] for way in found.values()}
    status = next(s for s in ("against", "settled", "agrees") if s in says)
    _, fee, whole, _ = max(found.values(), key=lambda way: (way[3], way[1] is None))
    return _Followed(status, tuple(found), fee, whole)


def _ways(values: list[float], refunds_only: bool = False) -> tuple[int, ...]:
    """How one side of the ledger may be written: 1 when its amounts are positive, -1 when they
    have a minus, both when the column has both signs and one of them is money that came back."""
    minus = sum(v < 0 for v in values)
    if not minus:
        return (1,)
    return (-1,) if minus == sum(bool(v) for v in values) and not refunds_only else (1, -1)


_EXPORT_SIGNS = "export the file with a minus on payments, or with debit and credit columns"


class _Payments:
    """The transactions of a file as columns of cells, and every way their amounts can be read."""

    def __init__(self, table: _Table, rows: list[dict], numbers: list[int], order: int | None, skip: set[int]):
        self.table, self.name, self.header, self.rows, self.order = table, table.name, table.header, rows, order
        self.cells = {at: [r["cells"][at] for r in rows] for at in range(len(self.header))}
        self.numbers = numbers
        self.words = [at for at in range(len(self.header)) if at not in numbers and at not in skip]
        self.known = [at for at in _called(self.header, _AMOUNT) if at in numbers]
        self.out, self.into = ([at for at in _ledger(self.header, side) if at in numbers] for side in ("out", "in"))
        others = {*self.known, *self.out, *self.into}
        self.maybe = [at for at in numbers if at not in others and not set(fold(self.header[at]).split()) & _NOT_AMOUNT
                      and not _about_balance(self.header, at)]
        self.shared = decimal_convention(cell for at in others for cell in self.cells[at])
        self.decimal = {at: decimal_convention(self.cells[at]) or self.shared for at in numbers}
        self.values = {at: [None if _blank(cell) else _plain(cell, self.decimal[at]) for cell in self.cells[at]]
                       for at in numbers}
        self.against: list[_Reading] = []
        self.unproven: list[str] = []
        self.halves: list[tuple[int, int]] = []
        self.unmarked = ""
        self.follows: dict[_Reading, _Followed] = {}

    def not_split(self, money: list[int]):
        return _split_amount_check(self.name, self.header, self.table.rows, self.table.delimiter, money)

    def said(self, at: int) -> str:
        return f"the {_named(self.header, at)}"

    def confirmed(self, reading: _Reading) -> bool:
        """Whether other columns say the same as a reading by signs: a direction, or debit and credit."""
        return any(len(r.columns) > 1 and r.values == reading.values for r in self.follows)

    def refuse(self, row: dict, at: int) -> None:
        """Say why a cell with something in it gave no amount."""
        _amount(row["cells"][at], self.decimal[at], self.name, row["line"], _named(self.header, at))

    def amounts(self, at: int) -> list[float] | None:
        """The amounts of a column that has one on every line, else None. One that cannot be
        read in a column that is known by its name refuses the file."""
        for row, value in zip(self.rows, self.values[at], strict=True):
            if value is None and not _blank(row["cells"][at]):
                if at in self.maybe:
                    return None
                self.refuse(row, at)
        return None if None in self.values[at] else self.values[at]

    def add(self, found: list[_Reading], reading: _Reading) -> None:
        """Keep a reading unless a balance contradicts it."""
        follow = _follow(reading.values, {at: v for at, v in self.values.items() if at not in reading.columns}, self.order)
        reading = replace(reading, settled=follow.status == "settled")
        by_signs = len(reading.columns) == 1
        named = [at for at in _called(self.header, _RUNNING) if at in self.numbers and at not in reading.columns
                 and sum(v is not None for v in self.values[at]) > 1]
        if follow.status == "against" or (named and not follow.status and not by_signs):
            self.against.append(replace(reading, columns=follow.balances or tuple(named)))
            return
        self.follows[reading] = follow
        found.append(reading)

    # one column of amounts with signs

    def signed(self, at: int) -> list[_Reading]:
        values = self.amounts(at)
        if values is None:
            return []
        # Only half of the lines are in a column whose other lines are in the next one.
        half = [c for c in self.numbers if c != at and any(self.values[c]) and all(
            bool(v) != bool(w) for v, w in zip(values, self.values[c], strict=True))]
        self.halves += [(at, c) for c in half]
        if half or any(self.values[c][i] for c in self.out + self.into if c != at for i, v in enumerate(values) if not v):
            return []
        if any(v > 0 for v in values) and not any(v < 0 for v in values) and not any(
                cell.strip().startswith("+") for cell in self.cells[at]):
            self.unproven.append(self.said(at))
            return []
        note = "" if at in self.known else f"{_sentence(self.said(at))} is read as the amount of each payment."
        return [_Reading(f"the signs in {self.said(at)}", (at,), tuple(values), 0 if at in self.known else 2, note=note)]

    # two columns, one filled on each line

    def pair(self, out: int, into: int, rank: int) -> list[_Reading]:
        debits, credits = self.values[out], self.values[into]
        if rank and not (any(debits) and any(credits)):
            return []
        for row, d, c in zip(self.rows, debits, credits, strict=True):
            for at in (out, into):
                if self.values[at][row["at"]] is None and not _blank(row["cells"][at]):
                    if at in self.maybe:
                        return []
                    self.refuse(row, at)
            if d and c and not rank:
                self.not_split([out, into])(row["line"], row["cells"])      # 45,90 without quotes
                raise BankFileError(f"{self.name}, line {row['line']} has an amount in both {self.said(out)} and "
                                    f"{self.said(into)}")
            if d is None and c is None and not rank:
                raise BankFileError(f"{self.name}, line {row['line']}: {self.said(out)} is empty, and so is {self.said(into)}")
            if rank and bool(d) == bool(c):
                return []
        back = [bool(_CAME_BACK.search(r["text"])) for r, d in zip(self.rows, debits, strict=True) if d]
        ways = _ways([d or 0.0 for d in debits], bool(back) and all(back))
        return [_Reading(f"{self.said(out)} with payments as {'positive' if a > 0 else 'negative'} amounts and "
                         f"{self.said(into)} with income as {'positive' if b > 0 else 'negative'} amounts",
                         (out, into), tuple(-a * d if d else b * c if c else 0.0
                                            for d, c in zip(debits, credits, strict=True)), rank,
                         both_signs=self.said(out if len(ways) > 1 else into))
                for a in ways for b in sorted({1, *_ways([c or 0.0 for c in credits])}, reverse=True)]

    # one column of amounts and one of words

    def marked(self, at: int, mark: int, sides: list[str]) -> list[_Reading]:
        values = self.amounts(at)
        if values is None:
            return []
        for row, v, s in zip(self.rows, values, sides, strict=True):
            if v and not s:
                self.unmarked = f"{self.said(mark)} is empty on line {row['line']}"
                return []
        title = self.header[mark]
        words = {fold(cell) for cell in self.cells[mark] if cell.strip()}
        by_name = (_about_direction(title) or _bare_name(title) in _KIND) and not set(fold(title).split()) & _NOT_DIRECTION
        doubt = "" if by_name or not words & _ALSO_A_KIND else (
            f'{self.said(mark)} says debit or credit, but its name does not say whether that is the direction of the payment '
            f'or a kind of card; name it "D/C" if it is the direction, or {_EXPORT_SIGNS}')
        note = "" if by_name and _about_direction(title) else (
            f"{_sentence(self.said(mark))} is read as the direction of each payment.")
        if at not in self.known:
            note = f"{_sentence(self.said(at))} is read as the amount of each payment. {note}".strip()
        debits = [v for v, s in zip(values, sides, strict=True) if s == "out"]
        credits = [v for v, s in zip(values, sides, strict=True) if s == "in"]
        back = [bool(_CAME_BACK.search(r["text"])) for r, v, s in zip(self.rows, values, sides, strict=True) if v and s == "out"]
        return [_Reading(f"{self.said(at)} with the direction from {self.said(mark)}"
                         + (" and a minus on refunds" if a > 0 and any(v < 0 for v in debits) else
                            " and a minus on payments" if a < 0 else ""), (at, mark),
                         tuple((-a * v if s == "out" else b * v) if v else 0.0 for v, s in zip(values, sides, strict=True)),
                         0 if at in self.known else 2, doubt=doubt, note=note,
                         both_signs=self.said(at))
                for a in _ways(debits, bool(back) and all(back)) for b in sorted({1, *_ways(credits)}, reverse=True)]

    def directions(self) -> tuple[list[tuple[int, list[str]]], str]:
        """The columns whose every word means debit or credit, and why a column that has such
        words is not one of them. An unknown word under a name for the direction refuses the
        file."""
        found, aside = [], ""
        rows = [(r["line"], r["cells"]) for r in self.rows]
        for at in self.words:
            title = self.header[at]
            side = _side_of(self.header, rows, at)
            sides = [side(cell) for cell in self.cells[at]]
            if _about_balance(self.header, at):
                continue
            strange = next(((r["line"], c) for r, c, s in zip(self.rows, self.cells[at], sides, strict=True)
                            if not s and not _blank(c)), None)
            words = set(fold(title).split())
            if words & _NOT_DIRECTION and not words & _SIGN_WORDS and {fold(c) for c in self.cells[at] if c.strip()} & _ALSO_A_KIND:
                if any(sides):
                    aside = f"{self.said(at)} is about a card, an account or a product and not about the direction"
                continue
            if strange and _about_direction(title):
                raise BankFileError(f'{self.name}, line {strange[0]}: {self.said(at)} says {_word(strange[1])}, which '
                                    f"does not say debit or credit; {_EXPORT_SIGNS}")
            if any(sides) and strange:
                aside = f'{self.said(at)} says {_word(strange[1])} on line {strange[0]}, which does not say debit or credit'
            elif any(sides):
                found.append((at, sides))
        return found, aside

    def read(self) -> tuple[_Reading, _Followed]:
        """The one reading that the file proves, or :class:`BankFileError`."""
        found: list[_Reading] = []
        marks, aside = self.directions()
        amounts = self.known or self.maybe
        for at in [*self.known, *self.maybe]:
            for reading in self.signed(at):
                self.add(found, reading)
        for at in amounts:
            for mark, sides in marks:
                for reading in self.marked(at, mark, sides):
                    self.add(found, reading)
        pairs = [(d, c, 0) for d in self.out for c in self.into]
        others = [*self.known, *self.maybe]
        if not pairs:
            pairs = [(d, c, 1) for d in self.out for c in others] + [(d, c, 1) for d in others for c in self.into]
        broken = None
        for out, into, rank in pairs:
            try:
                for reading in self.pair(out, into, rank):
                    self.add(found, reading)
            except BankFileError as exc:
                broken = exc                # unless an amount column says it without them
        unknown = []
        for out, into in itertools.permutations(self.maybe, 2) if len(self.maybe) < 12 else ():
            for reading in self.pair(out, into, 2):
                follow = _follow(reading.values, {at: v for at, v in self.values.items() if at not in (out, into)}, self.order)
                if follow.status == "settled":
                    self.add(found, reading)
                else:
                    unknown.append((out, into))
        if broken and not any(r.rank == 0 for r in found):
            raise broken
        if not found:
            raise BankFileError(f"{self.name}: {self.why_not(aside, unknown)}")
        chosen = _decide(self.name, found, "export the file with only one of them, or with a running balance")
        for side in self.out + self.into:
            if side not in chosen.columns and any(
                    v and abs(v) != abs(w) for v, w in zip(self.values[side], chosen.values, strict=True)):
                raise BankFileError(f"{self.name}: {self.said(side)} has amounts that {chosen.said} do not give; export the file "
                                    "with both the debit and the credit column, or without them")
        if chosen.rank == 2 and not chosen.settled:
            if unknown:
                raise BankFileError(f"{self.name}: {self.why_not(aside, unknown)}")
            self.no_rival(chosen)
        return chosen, self.follows[chosen]

    def no_rival(self, chosen: _Reading) -> None:
        """Refuse a column that is the amount only by its cells when another could be too."""
        at = chosen.columns[0]
        taken = {*chosen.columns, *self.follows[chosen].balances, self.follows[chosen].fee}
        for other in [*self.known, *self.maybe]:
            reference = len(chosen.columns) == 1 and other in self.maybe and _whole(self.cells[other])
            if reference or other in taken and other not in self.known:
                continue
            if [abs(v or 0.0) for v in self.values[other]] != [abs(v or 0.0) for v in self.values[at]]:
                raise BankFileError(f"{self.name}: it is not certain whether {self.said(at)} or {self.said(other)} holds the "
                                    'amount of each payment; name the right one "Amount"')

    def why_not(self, aside: str, unknown: list[tuple[int, int]]) -> str:
        why = f"; {aside or self.unmarked}" if aside or self.unmarked else ""
        if self.against:
            reading = self.against[0]
            balance = " and ".join(self.said(at) for at in reading.columns)
            return (f"{reading.said} {'do' if reading.said.startswith('the signs') else 'does'} not agree with {balance}, so "
                    f"spending cannot be told from income{why}; export the file for one account and with every line, or "
                    "without the balance")
        if unknown or self.halves:
            out, into = (unknown or self.halves)[0]
            return (f"{self.said(out)} and {self.said(into)} hold the payments and the income, but nothing shows which is "
                    'which; name them "Debit" and "Credit", or export the file with a running balance')
        if self.unproven:
            return (f"every amount in {self.unproven[0]} is positive, so spending cannot be told from income{why}; "
                    f"{_EXPORT_SIGNS}")
        half = [*self.out, *self.into]
        if half and not self.known:
            return (f'there is {self.said(half[0])} but not its counterpart, and no "amount" column; export the file with '
                    "both the debit and the credit column")
        for at in self.known:
            if self.amounts(at) is None:
                row = next(r for r in self.rows if _blank(r["cells"][at]))
                return f"line {row['line']}: {self.said(at)} is empty; export the file with an amount on every line"
        return f'no "amount" column was found{why}; name the column with the amounts "Amount"'


# ── the day of each transaction ──────────────────────────────────────────────

class _Days:
    """The column with the day of each transaction."""

    def __init__(self, name: str, header: list[str], rows: list, comma: bool):
        self.name, self.header = name, header
        likely, value_days, other = [], [], []
        for at, title in enumerate(header):
            cells = [cells[at] for _, cells in rows if cells[at].strip()]
            good = [cell for cell in cells if _date_cell(cell)]
            named = _bare_name(title) in _DATE
            if len(good) * 2 < len(cells) or not good or (not named and all(_written(c) == "digits" for c in good)):
                continue
            if _OTHER_DAY.search(fold(title)):
                other.append(at)
            elif not named and _VALUE_DAY.search(fold(title)):
                value_days.append(at)
            else:
                likely.append(at)
        likely.sort(key=lambda at: (_bare_name(header[at]) not in _DATE,
                                    _DATE.index(_bare_name(header[at])) if _bare_name(header[at]) in _DATE else at))
        self.columns = likely or value_days + (other if value_days else [])
        if not self.columns and other:
            raise BankFileError(f"{name}: the {_named(header, other[0])} is another date and not the day of each transaction; "
                                'export the file with that day too, or name the column "Date" if it is that day')
        self.spare = [] if self.columns != likely else value_days       # for a line without a better day
        self.other = other if self.columns == likely else []
        self.months_first: dict[int, bool] = {}
        for at in self.spare:
            with contextlib.suppress(BankFileError):
                self.months_first[at] = self._order(at, rows, comma)
        for at in list(self.columns):
            try:
                self.months_first[at] = self._order(at, rows, comma)
            except BankFileError:
                if at == self.columns[0]:
                    raise
                self.columns.remove(at)     # only a column that every line writes the same way

    def _order(self, at: int, rows: list, comma: bool) -> bool:
        cells = [cells[at] for _, cells in rows if _date_cell(cells[at])]
        column = f"{self.name}: the {_named(self.header, at)}"
        if len({_written(cell) for cell in cells}) > 1:
            raise BankFileError(f"{column} has dates written in more than one way; export it with dates such as 2026-12-31")
        # Month-first countries write a decimal point, and a bank with Romanian column names
        # writes 01/12/2026 day first; Excel in English re-saves it as 12/1/2026, without zeros.
        romanian = fold(self.header[at]).startswith("data") and not any(
            re.match(r"\s*(?:\d[/-]|\d+[/-]\d[/-])", cell) for cell in cells)
        try:
            us = date_order(cells, day_first=comma or romanian)
        except ValueError:
            raise BankFileError(f"{column} has dates written day first and others month first; export it with dates such as "
                                "2026-12-31") from None
        if us is None:
            raise BankFileError(f"{column} can be read day first or month first; export it with dates such as 2026-12-31, or "
                                "for a period that has a day after the 12th")
        return us

    def day(self, cells: list[str], first: int | None = None) -> datetime | None:
        """The day of a line; a card payment may have no booking date yet, but another one."""
        order = [*(self.columns if first is None else [first, *(at for at in self.columns if at != first)]),
                 *(at for at in self.spare if at in self.months_first)]
        at = next((at for at in order if cells[at].strip()), None)
        return None if at is None else parse_date(cells[at], us=self.months_first[at])

    def text(self, cells: list[str]) -> str:
        return next((cells[at].strip() for at in [*self.columns, *self.spare] if cells[at].strip()), "")

    def check(self, kept: list[dict]) -> None:
        """Refuse the file when another date column would move money to another month, or into
        or out of the last 30 days. The day of a payment and the day it was booked, both known
        by name, may be days apart."""
        def moments(days: list) -> list:
            newest = max((d for d in days if d), default=None)
            return [d and (d.year, d.month, d >= newest - timedelta(days=30)) for d in days]
        mine = [r["date"] for r in kept]
        for at in self.columns[1:]:
            days = [self.day(r["cells"], at) for r in kept]
            names = {_bare_name(self.header[self.columns[0]]), _bare_name(self.header[at])}
            if any(names <= pair and len(names) > 1 for pair in _TWO_DAYS):
                differ = any(a and b and abs((a - b).days) > 31 for a, b in zip(mine, days, strict=True))
            else:
                differ = moments(mine) != moments(days)
            if differ:
                raise BankFileError(f"{self.name}: the {_named(self.header, self.columns[0])} and the {_named(self.header, at)} "
                                    "give different days for the same payment; export the file with only the day of the "
                                    "transaction")


# ── transactions ─────────────────────────────────────────────────────────────

def _bare_totals(rows: list[dict], name: str) -> int:
    """How many lines have a total in their name and stay, as payments to a shop. One whose
    amount is the sum of other lines may be a total, and refuses the file."""
    everything, section = _Sums(), _Sums()
    days: dict = defaultdict(_Sums)
    after: dict[int, _Sums] = {}            # by the place of the marked line before them
    before: dict[int, tuple] = {}           # the lines since the last marked one, and all so far
    for i, r in enumerate(rows):
        if r["bare"]:
            before[i] = (section, everything.copy())
            section = after[i] = _Sums()
            continue
        groups = [everything, section]
        if r["date"]:
            groups += [days[r["date"].date()], days[r["date"].year, r["date"].month]]
        for group in groups:
            group.add(r["amount"])
    for i, sums in before.items():
        row = rows[i]
        if row["bare"] == "shop":
            continue
        day = (row["date"].date(), (row["date"].year, row["date"].month)) if row["date"] else ()
        if any(group.has(row["amount"]) for group in (*sums, after[i], everything, *(days[d] for d in day))):
            raise BankFileError(f"{name}, line {row['line']} may be a transaction or the total of the others; "
                                "remove that line from the file if it is a total, or change its name if it is a shop")
    return len(before)


def _closing_line(rows: list[dict], name: str) -> None:
    """Refuse a file whose last line is the sum of all the others, whatever it is called."""
    dated = [r for r in rows if r["date"]]
    if len(dated) < 4 or dated[-1]["bare"]:
        return
    others = _Sums()
    for r in dated[:-1]:
        others.add(r["amount"])
    if others.has(dated[-1]["amount"]):
        raise BankFileError(f"{name}, line {dated[-1]['line']} holds the sum of all the other lines; remove that line from the "
                            "file if it is a total, or move it up if it is a payment")


class _Sums:
    """The spending and the income of some lines, and whether an amount is one of them or both."""

    def __init__(self, out: float = 0.0, into: float = 0.0):
        self.out, self.into = out, into

    def copy(self) -> _Sums:
        return _Sums(self.out, self.into)

    def add(self, amount: float) -> None:
        self.out, self.into = self.out + min(amount, 0.0), self.into + max(amount, 0.0)

    def has(self, amount: float) -> bool:
        return bool(amount) and any(abs(abs(amount) - abs(total)) < 0.005
                                    for total in (self.out, self.into, self.out + self.into))


def _numbers(header: list[str], rows: list, skip: set[int]) -> list[int]:
    """The columns of amounts. One with a cell that is not an amount is among them while most
    are, so that the line can be named instead of the column being passed over."""
    sides = _ledger(header, "out") + _ledger(header, "in")
    named = _called(header, _AMOUNT) + sides
    return [at for at in range(len(header)) if at not in skip
            and (_numeric([cells[at] for _, cells in rows]) >= (0.01 if at in named else 0.5)
                 or at in sides and all(_blank(cells[at]) for _, cells in rows))]       # nothing came in, or went out


def _nothing_in(header: list[str], numbers: list[int], cells: list[str], called: str, when: datetime | None) -> bool:
    """Whether a line is no transaction: called a total with both a debit and a credit, which no
    payment has, or without a date and without an amount."""
    known = [[at for at in columns if at in numbers]
             for columns in (_ledger(header, "out"), _ledger(header, "in"), _called(header, _AMOUNT))]
    out, into, amount = ([at for at in columns if re.search("[1-9]", cells[at])] for columns in known)
    if called and out and into and not amount:
        return True
    return when is None and not (out or into or amount) and any(known)


def _section_currency(cells: list[str], caption: bool, stated: str) -> str:
    """The currency of the lines after a line of text. A *caption* stands where the days are and
    says nothing but the account and its currency (``Cont curent EUR``). Other text is mostly the
    rest of a payment's description (``Suma: 50,00 EUR``); one that could still be a caption leaves
    the currency not stated."""
    text = " ".join(cells)
    alone = "" if any(_number_cell(cell) for cell in cells) else _account_code(text)
    if caption and alone:
        return alone
    text = re.sub("€|\\beuros?\\b", " EUR ", text, flags=re.IGNORECASE)
    upper = text.upper() if caption or set(fold(text).split()) & _CURRENCY_WORDS else re.sub(r"\blei\b", "LEI", text)
    codes = {"RON" if code == "LEI" else code for code in _CODE_RE.findall(upper)}
    if len(codes) != 1:
        return "" if caption and codes - {stated} else stated
    code = codes.pop()
    may_be = caption or alone or cells[0].strip() or set(fold(text).split()) & (_ACCOUNT_WORDS | _CURRENCY_WORDS)
    return "" if may_be and code != stated else stated


def _kept_lines(table: _Table, days: _Days, numbers: list[int], status_in: list[int]) -> tuple[list[dict], dict, bool]:
    """The transactions, how many other lines there are of each kind, and whether a payment
    that did not go through is among those."""
    name = table.name
    dated = [i for i, (_, cells) in enumerate(table.rows) if days.day(cells)]
    kept: list[dict] = []
    left_out = undone = waiting = 0
    stated = _stated_above(table.above)
    for i, (line, cells) in enumerate(table.rows):
        written, when = days.text(cells), days.day(cells)
        labels = {_summary(cell) for cell in cells}
        called = next((kind for kind in ("total", "named", "shop") if kind in labels), "")
        if "sum" in labels or ("total" in labels and not written) or (called and _summary(written)):
            left_out += 1
            continue
        filled = any(not _blank(cells[at]) for at in numbers)
        if when is None and not filled:
            stated = _section_currency(cells, bool(written), stated)
            left_out += 1
            continue
        if _nothing_in(table.header, numbers, cells, called, when):
            if when is None and not called:     # a section whose words stand under the amounts
                stated = _section_currency(cells, bool(written), stated)
            left_out += 1
            continue
        if when is None and not written and any(_date_cell(cells[at]) for at in days.other):
            raise BankFileError(f"{name}, line {line}: the {_named(table.header, days.columns[0])} is empty, and the only date there "
                                "is another one; export the file with the day of every transaction")
        if when is None and written:
            if any(c.isdigit() for c in written) or dated and dated[0] < i < dated[-1]:
                raise BankFileError(f"{name}, line {line}: the {_named(table.header, days.columns[0])} does not hold a date; "
                                    "export it with dates such as 2026-12-31")
            left_out += 1                   # words instead of a date, under or over the transactions
            continue
        status = fold(" ".join(cells[at] for at in status_in))
        if _UNDONE.search(status):
            undone += 1
            continue
        waiting += bool(_WAITING.search(status))
        kept.append({"at": len(kept), "line": line, "cells": cells, "date": when, "bare": called if when else "",
                     "text": fold(" ".join(cell for at, cell in enumerate(cells) if at not in numbers)), "stated": stated})
    return kept, {"left out": left_out, "undone": undone, "waiting": waiting}, bool(undone)


def read_transactions(raw_path: object) -> tuple[list[dict], list[str]]:
    """``(transactions, notes)`` of a transactions export, or :class:`BankFileError`.

    Each is ``{date, amount, category, currency}``: a negative amount is spending. The date is
    None for a line without one, and the currency is "" when the file does not state it. An
    amount that cannot be read refuses the file, since a total without that line would be wrong.
    """
    table = _table(raw_path, dated=True, required=[("amount", (*_AMOUNT, *_DEBIT, *_CREDIT))])
    name, header = table.name, table.header
    # Closing lines are written under columns that are not theirs.
    plain = [(line, cells) for line, cells in table.rows if not {_summary(cell) for cell in cells} & {"sum", "total"}]
    if not plain:
        raise BankFileError(f"{name} has column names but no transactions under them")
    calendar = {at for at in range(len(header)) if any(_date_cell(cells[at]) for _, cells in plain)
                and sum(_date_cell(cells[at]) for _, cells in plain) * 2 >= sum(bool(cells[at].strip()) for _, cells in plain)}
    numbers = _numbers(header, plain, calendar)
    comma = any(decimal_convention(cells[at] for _, cells in plain) == "," for at in numbers)
    days = _Days(name, header, plain, comma)
    if not days.columns:
        raise BankFileError(_no_days(name, header, plain))
    currency_at = _currency_column(name, header, [(line, cells) for line, cells in plain if days.day(cells)],
                                   calendar | set(numbers))
    taken = {*calendar, *numbers} | ({currency_at} if currency_at is not None else set())
    status_in = _status_columns(name, header, plain, taken)
    kept, other, undone = _kept_lines(table, days, numbers, status_in)
    if not kept:
        raise BankFileError(f"{name} has column names but no transactions under them"
                            + (" that went through" if undone else ""))
    dates = [r["date"] for r in kept if r["date"]]
    order = None if not dates or dates[0] == dates[-1] else -1 if dates == sorted(dates) else (
        1 if dates == sorted(dates, reverse=True) else None)
    payments = _Payments(table, kept, numbers, order, taken - set(numbers) | set(status_in))
    chosen, follow = payments.read()
    not_split = payments.not_split(list(chosen.columns))
    for r, value in zip(kept, chosen.values, strict=True):
        not_split(r["line"], r["cells"])
        r["amount"] = value
    left_out = other["left out"]
    days.check(kept)
    called_total = _bare_totals(kept, name)
    if follow.status != "settled":
        _closing_line(kept, name)
    notes = [chosen.note] if chosen.note else []
    notes += _doubts(payments, chosen, kept)
    notes += _fees(payments, chosen.columns, follow, kept)
    category_at = _column(header, _CATEGORY)
    for r in kept:
        at = next((at for at in chosen.columns if at in numbers and payments.values[at][r["at"]]), chosen.columns[0])
        r["currency"] = _currency_at(name, r["line"], header, r["cells"], at, currency_at) or r["stated"]
        r["category"] = (label(r["cells"][category_at]).lower() if category_at is not None else "") or "other"
    _whose_currency(name, header, currency_at, [at for at in chosen.columns if at in numbers],
                    list(zip(chosen.values, (r["currency"] for r in kept), strict=True)),
                    {at: payments.values[at] for at in payments.maybe if at not in {*chosen.columns, *follow.balances, follow.fee}},
                    [(r["line"], r["cells"]) for r in kept])
    notes += unstated_currency(kept)
    undated = sum(t["date"] is None for t in kept)
    if undated:
        notes.append(f"{undated} of {len(kept)} transactions have no date and are not in the figures.")
    if other["undone"]:
        notes.append(f"{_lines(other['undone'], 'left out')}: the bank says the payment was reverted, declined or cancelled.")
    if other["waiting"]:
        notes.append(f"{_lines(other['waiting'], 'still pending')}, counted in the figures.")
    if left_out:
        notes.append(f"{_lines(left_out, 'left out')}: a total, a balance or a caption, not a transaction.")
    if called_total and all(r["bare"] in {"", "total"} for r in kept):
        notes.append(f"{_lines(called_total, 'called Total')}, counted as a payment to a shop of that name.")
    elif called_total:
        notes.append(f"{_lines(called_total, 'with Total in the name')}, counted as payments.")
    return [{key: r[key] for key in ("date", "amount", "category", "currency")} for r in kept], notes


def _no_days(name: str, header: list[str], rows: list) -> str:
    """Why no column gives the days."""
    for at in _called(header, _AMOUNT + _DEBIT + _CREDIT):
        for line, cells in rows:
            if not _blank(cells[at]) and any(_date_cell(cell) for cell in cells):
                _amount(cells[at], decimal_convention(c[at] for _, c in rows), name, line, _named(header, at))
    named = _called(header, _DATE)
    if named:
        return (f"{name}: no line has a readable date in the {_named(header, named[0])}; export it with dates such as "
                "2026-12-31")
    return f'{name} has no "date" column; give the column with the day of each transaction that name'


def unstated_currency(rows: list[dict]) -> list[str]:
    """A note when amounts have no currency, which is never guessed."""
    missing = sum(not r["currency"] for r in rows)
    if not missing:
        return []
    return ["The bank data does not say in which currency " + ("its amounts are" if missing == len(rows) else "some amounts are")
            + "; they are given without one."]


def _doubts(payments: _Payments, chosen: _Reading, kept: list[dict]) -> list[str]:
    """What a person should know about a reading that rests on signs alone, or on no balance."""
    header, notes = payments.header, []
    alone = len(chosen.columns) == 1 and not payments.confirmed(chosen)
    spent, received = sum(r["amount"] < 0 for r in kept), sum(r["amount"] > 0 for r in kept)
    if alone and spent and not received:
        notes.append(f"Every amount in the {_named(header, chosen.columns[0])} has a minus, so all are counted as spending.")
    plus = any(cell.strip().startswith("+") for cell in payments.cells[chosen.columns[0]])
    earned = any(r["amount"] > 0 and _EARNED.search(r["text"]) for r in kept)
    if alone and received and not plus and (received > spent or not earned):
        notes.append("Amounts with a minus are counted as spending and the others as income. If this is a card export "
                     "that lists purchases as positive amounts, the two are the wrong way round in these figures.")
    return notes


def _fees(payments: _Payments, used: tuple[int, ...], follow: _Followed, kept: list[dict]) -> list[str]:
    """Take the fees off the amounts when the running balance shows that the bank did, and say
    which amounts of the file are not in the figures."""
    header, notes = payments.header, []
    if follow.fee is not None:
        paid = 0
        for r, fee in zip(kept, payments.values[follow.fee], strict=True):
            r["amount"] -= abs(fee or 0.0)
            paid += bool(fee)
        notes.append(f"{_lines(paid, 'with a fee')}: the fee is counted with the amount.")
    named = _fee_column(header, list(range(len(header))))
    for at in payments.maybe:
        if at not in {*used, *follow.balances, follow.fee, named} and any(payments.values[at]) and not _whole(payments.cells[at]):
            notes.append(f"The {_named(header, at)} also holds numbers; they are not in the figures.")
    for at in range(len(header)):
        if at == follow.fee or follow.whole and at == named:
            continue                        # and the amounts already hold a fee that the balance does not show apart
        cells = payments.cells[at]
        if at == named and any(not _blank(cell) and _plain(cell, payments.shared or ".") is None for cell in cells):
            notes.append("The file has a fee column that cannot be read; the fees are not in the figures.")
        elif at == named and any(payments.values.get(at, ())):
            notes.append(f"{_lines(sum(bool(v) for v in payments.values[at]), 'with a fee')}: the fees are not in the figures, "
                         "because the file does not show whether the amounts already hold them.")
    return notes


# ── balances ─────────────────────────────────────────────────────────────────

def read_balances(raw_path: object) -> tuple[list[dict], list[str]]:
    """``(accounts, notes)`` of a balances export, or :class:`BankFileError`. The currency is ""
    when the file does not state it."""
    table = _table(raw_path, dated=False, required=[("account", _ACCOUNT), ("balance", (*_RUNNING, *_AMOUNT))])
    name, header = table.name, table.header
    account_at = _account_column(header, table.rows)
    rows = [(line, cells) for line, cells in table.rows
            if not {_summary(cells[account_at] or cell) for cell in cells} & {"sum", "total"}]
    if not rows:
        raise BankFileError(f"{name} has column names but no accounts under them")
    money = _balance_columns(name, header, rows, account_at)
    currency_at = _currency_column(name, header, rows, {account_at, *money} | {
        at for at in range(len(header)) if any(_date_cell(cells[at]) for _, cells in rows)})
    for line, cells in rows:
        if not label(cells[account_at]):
            raise BankFileError(f'{name}, line {line}: the "{label(header[account_at])}" column is empty')
    taken = {account_at, *money} | ({currency_at} if currency_at is not None else set())
    readings = [reading for at in money for reading in _balance_readings(table, rows, at, taken)]
    chosen = _decide(name, readings, "export the file with only one of them")
    not_split = _split_amount_check(name, header, rows, table.delimiter, [chosen.columns[0]])
    accounts, seen, owed, stated = [], set(), 0, _stated_above(table.above)
    for (line, cells), balance in zip(rows, chosen.values, strict=True):
        not_split(line, cells)
        account = label(cells[account_at], 64)
        about = " ".join(cell for at, cell in enumerate(cells) if at not in {*chosen.columns, currency_at})
        owed += balance > 0 and bool(_OWED.search(fold(about)) or _mark(account) == "in" and len(account) > 2)
        at = chosen.columns[0]
        currency = _currency_at(name, line, header, cells, at, currency_at) or _in_the_name(account) or stated
        if (account, currency) in seen:
            raise BankFileError(f"{name}, line {line}: the same account appears twice; "
                                "a balances file has one line per account")
        seen.add((account, currency))
        accounts.append({"account": account, "balance": balance, "currency": currency})
    _whose_currency(name, header, currency_at, [chosen.columns[0]], [(a["balance"], a["currency"]) for a in accounts], {
        at: [_plain(cells[at], decimal_convention(c[at] for _, c in rows) or ",") for _, cells in rows]
        for at in _numbers(header, rows, taken) if not set(fold(header[at]).split()) & _NOT_AMOUNT}, rows)
    _account_totals(accounts, [line for line, _ in rows], name)
    notes = unstated_currency(accounts)
    if len(table.rows) > len(rows):
        notes.append(f"{_lines(len(table.rows) - len(rows), 'left out')}: a total, not an account.")
    if owed:
        notes.append(f"{_lines(owed, 'named as a credit card or a loan')}: a positive balance there may be money owed, "
                     "not money in the account.")
    return accounts, notes + _not_understood(header, rows, chosen, taken)


def _account_column(header: list[str], rows: list) -> int:
    """The column with the accounts, which has something else than amounts and signs in it."""
    found = sorted(_called(header, _ACCOUNT), key=lambda at: _ACCOUNT.index(_bare_name(header[at])))
    return next((at for at in found if not all(
        _blank(cells[at]) or cells[at].strip() == "+" or _side(cells[at]) or "," in cells[at] and _number_cell(cells[at])
        for _, cells in rows)), found[0])


def _in_the_name(account: str) -> str:
    """The currency an account's name holds: ``Cont curent EUR``."""
    found = {"RON" if code == "LEI" else code for code in _CODE_RE.findall(re.sub(r"\blei\b", "LEI", account))}
    return found.pop() if len(found) == 1 else "" if found else _account_code(account)


def _balance_columns(name: str, header: list[str], rows: list, account_at: int) -> list[int]:
    """The columns that hold a balance by their name. A column called "Amount" is one when the
    file has no better one, no other numbers and no dates."""
    found = [at for at in _called(header, _RUNNING) if at != account_at]
    held = [at for at in found if _numeric([cells[at] for _, cells in rows]) > 0] or found
    if held:
        return held
    if _called(header, _DATE):
        raise BankFileError(f'{name} has no "balance" column; it looks like a list of transactions, '
                            "which belongs in the transactions CSV setting")
    found = _called(header, _AMOUNT)
    others = [at for at in _numbers(header, rows, {account_at, *found}) if not _whole([cells[at] for _, cells in rows])]
    if not found or others:
        raise BankFileError(f'{name} has no "balance" column'
                            + (f"; name the {_named(header, others[0])} so if it is the balance" if others else ""))
    return found


def _balance_signs(table: _Table, rows: list, balance_at: int, taken: set[int]) -> list[tuple[int, list[str]]]:
    """The columns that say whether each balance is held or owed, with ``"in"``, ``"out"`` or
    "" for each line. One such column with a word that is not known refuses the file."""
    header, found = table.header, []
    for at, title in enumerate(header):
        cells = [cells[at] for _, cells in rows]
        words = set(fold(title).split())
        sure = _about_direction(title) or bool(words & _SIDE_WORDS)
        kind = words & _NOT_DIRECTION
        if at in taken or kind - _ACCOUNT_WORDS or kind and not sure or not (sure or _about_balance(header, at)
                                                                             or not title.strip()):
            continue
        if any(_date_cell(c) for c in cells) or _numeric(cells) == 1.0 and not any(c.strip() in {"+", "-"} for c in cells) or (
                any(c.strip() for c in cells) and all(_currency_code(c) for c in cells if c.strip())):
            continue
        if not title.strip() and not _about_balance(header, at) and not any(_side_of(header, rows, at)(c) for c in cells):
            continue
        side = _side_of(header, rows, at)
        sides = [side(cell) for cell in cells]
        if not any(cell.strip() for cell in cells) and not sure:
            continue
        for (line, whole), cell, says in zip(rows, cells, sides, strict=True):
            if says or not _plain(whole[balance_at], ","):
                continue
            if not sure and (set(fold(cell).split()) - _BALANCE_NAME) <= _BALANCE_KINDS and not (_blank(cell) and any(sides)):
                continue                    # "Closing", "Disponibil": which balance it is
            why = "is empty" if _blank(cell) else f'says {_word(cell)}, which does not say debit or credit'
            raise BankFileError(f"{table.name}, line {line}: the {_named(header, at)} {why}, so money owed cannot be told from "
                                "money in the account; export the balance with its own sign, without that column")
        if any(sides):
            found.append((at, sides))
    return found


def _balance_readings(table: _Table, rows: list, at: int, taken: set[int]) -> list[_Reading]:
    """Every way one column of balances can be read: by its own signs, or by each column that
    says which are owed."""
    name, header = table.name, table.header
    decimal = decimal_convention(cells[at] for _, cells in rows)
    values = [_amount(cells[at], decimal, name, line, _named(header, at)) for line, cells in rows]
    signs = _balance_signs(table, rows, at, taken)
    if not signs:
        marks = _sign_columns(rows, at)
        for (line, cells), balance in zip(rows, values, strict=True):
            unclear = _unclear_mark(header, cells, balance, taken, marks) if balance else ""
            if unclear:
                raise BankFileError(f"{name}, line {line}: {unclear}")
        return [_Reading(f"the {_named(header, at)}", (at,), tuple(values))]
    found = []
    for mark, sides in signs:
        for (line, _), value, side in zip(rows, values, sides, strict=True):
            if side == "in" and value < 0:
                raise BankFileError(f"{name}, line {line}: the {_named(header, mark)} says credit while the balance is "
                                    "negative, so money owed cannot be told from money in the account; export the balance "
                                    "with its own sign, without that column")
        found.append(_Reading(f"the {_named(header, at)} with the sign from the {_named(header, mark)}", (at, mark), tuple(
            -abs(v) if side == "out" and v else v for v, side in zip(values, sides, strict=True))))
    return found


def _sign_columns(rows: list, balance_at: int) -> set[int]:
    """The columns with nothing but a plus or a minus, which is not only how a bank prints an
    empty cell: there is a plus too, or it stands before the balance."""
    found = set()
    for at in range(len(rows[0][1])):
        cells = {cells[at].strip() for _, cells in rows} - {""}
        if cells and cells <= {"+", "-", "\u2212", "\u2013"} and ("+" in cells or at == balance_at - 1):
            found.add(at)
    return found


def _unclear_mark(header: list[str], cells: list[str], balance: float, taken: set[int], signs: set[int]) -> str:
    """Why a column that is not known to give the sign makes this balance uncertain, or ""."""
    if balance > 0 and any(cells[at].strip() not in {"", "+"} for at in signs - taken):
        return (f"the {_named(header, next(at for at in signs - taken if cells[at].strip() not in {'', '+'}))} has a minus, while the "
                "balance is positive; export the balance with its own sign, without that column")
    for at, cell in enumerate(cells):
        if at in taken:
            continue
        says = _mark(cell)
        if says == "out" and balance < 0 or says == "in" and balance > 0 and len(fold(cell)) < 3:
            continue                        # it agrees with the sign the balance has
        if says:
            return (f"the {_named(header, at)} has a word for debit or credit, which can be the kind of card or the sign "
                    "of the balance; export the balance with its own sign, without that column")
        if balance > 0 and _title_says_owed(header[at], cell, balance):
            return (f"the {_named(header, at)} may say that this balance is owed, while the balance is positive; export "
                    "the balance with its own sign, without that column")
    return ""


def _title_says_owed(title: str, cell: str, balance: float) -> bool:
    """``Overdrawn: yes``, ``Is credit: false``, or the same amount again under ``Sold debitor``."""
    words = set(fold(title).split())
    if words & {"card", "cards", "direct"}:
        return False
    owed = any(len(w) > 2 for w in words & _MARK_OUT)
    held = any(len(w) > 2 for w in words & _MARK_IN)
    if owed != held and fold(cell) in (_YES if owed else _NO):
        return True
    return _mark(title) == "out" and any(_plain(cell, mark) == balance for mark in (".", ","))


def _not_understood(header: list[str], rows: list, chosen: _Reading, taken: set[int]) -> list[str]:
    """A note that names each column with words beside a positive balance that this reader does
    not know, under any column name: one of them could be a word for an overdraft."""
    if len(chosen.columns) > 1:
        return []                           # a column that gives the sign was found and read
    beside = [cells for (_, cells), value in zip(rows, chosen.values, strict=True) if value > 0]
    unread = [f"the {_named(header, at)}" for at in range(len(header)) if at not in taken and (
        any(_unknown_words(cells[at]) for cells in beside)
        or {cells[at].strip() for cells in beside} & {"-", "\u2212", "\u2013"} and any(not cells[at].strip() for _, cells in rows))]
    if not unread:
        return []
    if len(unread) > 5:
        unread[4:] = [f"{len(unread) - 4} more columns"]
    shown = " and ".join(filter(None, (", ".join(unread[:-1]), unread[-1])))
    says = "is not read. If it says" if len(unread) == 1 else "are not read. If one of them says"
    return [f"{shown[0].upper()}{shown[1:]} {says} that a balance is owed, that balance is not money in the account."]


def _unknown_words(cell: str) -> bool:
    """Whether a cell says something that is not an amount, a date, a reference with digits, a
    currency, or a plain word for an account and its balance."""
    if _blank(cell) or _number_cell(cell) or _date_cell(cell) or _currency_code(cell) or _mark(cell) or _OWED.search(fold(cell)) or (
            re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{8,30}", re.sub(r"\s", "", cell).upper(), re.ASCII)):
        return False
    words = [word for chunk in cell.split() if not re.search(r"\d", chunk) for word in re.findall(r"\w+", chunk) or [chunk]]
    return any(fold(word) not in _PLAIN_WORDS for word in words)


def _account_totals(accounts: list[dict], lines: list[int], name: str) -> None:
    """Refuse a file where an account named after a total ("Total economii") holds the sum
    of the accounts above it, or of all the others, and one where the last line does so
    under any name."""
    last = accounts[-1]
    rest = [a["balance"] for a in accounts[:-1] if a["currency"] == last["currency"]]
    if len(rest) > 1 and any(rest) and abs(sum(rest) - last["balance"]) < 0.005 and not _summary(last["account"]):
        raise BankFileError(f"{name}, line {lines[-1]} holds the sum of the other accounts; remove that line from the file if it "
                            "is a total, or put it first if it is an account")
    above: dict[str, list[float]] = {}
    for at, found in enumerate(accounts):
        code = found["currency"]
        if _summary(found["account"]) != "named":
            above.setdefault(code, []).append(found["balance"])
            continue
        others = [a["balance"] for a in accounts if a["currency"] == code and _summary(a["account"]) != "named"]
        for group in (above.pop(code, []), others):
            if group and abs(sum(group) - found["balance"]) < 0.005:
                raise BankFileError(f"{name}, line {lines[at]} may be an account or the total of the others; remove that "
                                    "line from the file if it is a total, or give the account another name")
