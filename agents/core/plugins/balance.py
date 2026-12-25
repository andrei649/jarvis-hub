"""
balance.py — Gecko Balance Reader Plugin.
Aggregates balances from ING API, Libra API, or a CSV the bank exports (``bank_csv``).
Returns realistic mock data, marked as such, when no source is configured. A source that is
configured and cannot be read returns no figures at all, and the reason.
"""
import asyncio
import contextlib
import logging
from collections import defaultdict
from datetime import timedelta

from .. import owner_clock
from ..http_client import PluginHTTPClient
from ..secret_refs import Configured
from . import bank_csv
from .degradation import degraded, is_degraded

logger = logging.getLogger("jarvis.gecko.balance")


_BALANCE_NEEDS = ["plugins.gecko_ing_client_id", "plugins.gecko_libra_token", "plugins.gecko_csv_path"]
_TX_NEEDS = ["plugins.gecko_tx_csv_path", "plugins.gecko_ing_client_id", "plugins.gecko_libra_token"]

MOCK_BALANCES = {
    "ing": [
        {"account": "RO12INGB1234567890", "balance": 12450.32, "currency": "RON"},
        {"account": "RO12INGB0987654321", "balance": 350.00, "currency": "EUR"},
    ],
    "libra": [
        {"account": "LIBRA123456", "balance": 3200.00, "currency": "RON"},
    ],
    "mock": True,
}

MOCK_BURN_RATE = {
    "monthly_spend": 4200.00,
    "monthly_income": 8500.00,
    "runway_months": 4.5,
    "top_categories": {"food": 1200, "utilities": 800, "transport": 600, "subscriptions": 350},
    "mock": True,
}


def _money(amount: float, currency: str) -> str:
    """An amount as a person reads it; without a currency when the file does not state one."""
    return f"{amount:,.2f} {currency}".rstrip()


def _mask_account(value: str) -> str:
    """Mask all but the last 4 characters of an account / IBAN for display.

    The reader only needs to *show* which account a balance belongs to, never the
    full number — so even when real ING/Libra data is wired in, the HUD and Gecko
    summaries never broadcast a full IBAN (which the PII scanner flags as HIGH).
    """
    s = str(value or "")
    if not any(c.isdigit() for c in s):
        return s                        # a name such as "Savings", not a number
    return s if len(s) <= 4 else "…" + s[-4:]


def _mask_accounts(data: dict) -> dict:
    """Copy a balances dict with every account number masked (keeps flags like 'mock')."""
    masked: dict = {}
    for source, accounts in data.items():
        if isinstance(accounts, list):
            masked[source] = [
                {**a, "account": _mask_account(a.get("account", ""))} if isinstance(a, dict) else a
                for a in accounts
            ]
        else:
            masked[source] = accounts
    return masked


class BalanceReaderPlugin:
    # H272: written as a reference to a stored secret, it is read there at each use.
    ing_client_id = Configured(setting="plugins.gecko_ing_client_id")
    ing_client_secret = Configured(setting="plugins.gecko_ing_client_secret")
    libra_token = Configured(setting="plugins.gecko_libra_token")

    def __init__(self, ing_client_id: str = "", ing_client_secret: str = "",
                 libra_token: str = "", csv_path: str = "", tx_csv_path: str = "", get_setting=None):
        self.client = PluginHTTPClient.for_plugin("balance")
        self.ing_client_id = ing_client_id
        self.ing_client_secret = ing_client_secret
        self.libra_token = libra_token
        self.csv_path = csv_path
        # Transactions CSV (date, amount, category[, currency]); amount<0 = spend,
        # amount>0 = income. Source for the real burn-rate computation.
        self.tx_csv_path = tx_csv_path
        # The two paths are read from Settings on each use, so a saved path works at once.
        self._get_setting = get_setting

    def _refresh_paths(self) -> None:
        get_setting = getattr(self, "_get_setting", None)
        if get_setting is not None:
            self.csv_path = str(get_setting("plugins.gecko_csv_path", "") or "").strip()
            self.tx_csv_path = str(get_setting("plugins.gecko_tx_csv_path", "") or "").strip()

    def available(self) -> bool:
        self._refresh_paths()
        return bool(self.ing_client_id or self.libra_token or self.csv_path)

    def has_transactions_source(self) -> bool:
        self._refresh_paths()
        return bool(self.ing_client_id or self.libra_token or self.tx_csv_path)

    def degradation_info(self) -> "dict | None":
        """None when a real balance source exists; otherwise why results are mock, or why
        the last read of the source that is set gave nothing."""
        if not self.available():
            return {"reason": "no balance source configured", "needs": list(_BALANCE_NEEDS)}
        source, reason = getattr(self, "_failed_read", None) or (None, "")
        if source is not None and source == self._balance_source():
            return {"reason": reason, "needs": list(_BALANCE_NEEDS)}
        return None

    def _balance_source(self) -> tuple:
        """What the balances are read from now; a changed file or path is a new source."""
        return (self.ing_client_id, self.libra_token, self.csv_path,
                bank_csv.signature(self.csv_path) if self.csv_path else None)

    async def _read_file(self, kind: str, path: str) -> tuple[list[dict], list[str]]:
        """``(rows, notes)`` of the balances or transactions CSV, off the event loop. An
        unchanged file is not parsed again."""
        cache = self.__dict__.setdefault("_file_cache", {})
        key = await asyncio.to_thread(bank_csv.signature, path)
        if key is None or cache.get(kind, (None,))[0] != key:
            reader = bank_csv.read_balances if kind == "balances" else bank_csv.read_transactions
            cache.pop(kind, None)
            rows, notes = await asyncio.to_thread(reader, path)
            cache[kind] = (key, rows, notes)
            return rows, notes
        return cache[kind][1], cache[kind][2]

    async def get_balances(self) -> dict:
        """Aggregated balances, with account numbers masked for display safety."""
        return _mask_accounts(await self._raw_balances())

    async def _raw_balances(self) -> dict:
        self._refresh_paths()
        problems: list[str] = []
        self._failed_read = None
        if self.ing_client_id:
            try:
                return await self._fetch_ing()
            except Exception as e:
                logger.warning(f"ING API failed: {e}")
                problems.append("ING did not return the balances")
        if self.libra_token:
            try:
                return await self._fetch_libra()
            except Exception as e:
                logger.warning(f"Libra API failed: {e}")
                problems.append("Libra did not return the balances")
        if self.csv_path:
            try:
                return await self._parse_csv()
            except bank_csv.BankFileError as e:
                logger.warning("Bank CSV not read: %s", e)
                problems.append(str(e))
            except Exception:
                logger.warning("Bank CSV not read", exc_info=True)
                problems.append("the balances CSV could not be read")
        if problems:
            # Configured but unread: no example accounts, which could pass for the owner's.
            reason = "; ".join(problems)
            self._failed_read = (self._balance_source(), reason)
            return degraded({}, reason=reason, needs=list(_BALANCE_NEEDS))
        return degraded(dict(MOCK_BALANCES), reason="no balance source configured", needs=list(_BALANCE_NEEDS))

    async def get_summary(self) -> str:
        data = await self.get_balances()
        lines = []
        for source, accounts in data.items():
            # Skip degradation metadata (mock/_mock/_degraded) — only real
            # account-list sources render as balance lines.
            if not isinstance(accounts, list) or source == "notes":
                continue
            lines.append(f"**{source.upper()}:**")
            for acct in accounts:
                lines.append(f"  {acct['account']}: {_money(acct['balance'], acct['currency'])}")
        if data.get("mock"):
            if not lines:
                return f"Balances could not be read: {data['_degraded']['reason']}."
            lines.append("_(mock data — configurează ING/Libra API în Admin → Plugins)_")
        return "\n".join(lines) if lines else "No balance data available."

    async def get_burn_rate(self, days: int = 30) -> dict:
        if self.has_transactions_source() or self.available():
            try:
                return await self._compute_burn_rate(days)
            except bank_csv.BankFileError as e:
                logger.warning("Transactions CSV not read: %s", e)
                return degraded({}, reason=str(e), needs=["plugins.gecko_tx_csv_path"])
            except Exception:
                logger.warning("Burn rate computation failed — returning degraded data", exc_info=True)
        return degraded(
            dict(MOCK_BURN_RATE),
            reason="burn-rate needs a transactions source",
            needs=["plugins.gecko_tx_csv_path"],
        )

    async def _fetch_ing(self) -> dict:
        url = "https://api.ing.com/v2/accounts"
        headers = {"Authorization": f"Bearer {self.ing_client_secret}"}
        resp = await self.client.get(url, headers=headers)
        resp.raise_for_status()
        data = resp.json()
        accounts = []
        for acct in data.get("accounts", []):
            accounts.append({
                "account": acct.get("iban", acct.get("id", "")),
                "balance": acct.get("balance", {}).get("amount", 0),
                "currency": acct.get("balance", {}).get("currency", "RON"),
            })
        return {"ing": accounts}

    async def _fetch_libra(self) -> dict:
        url = "https://api.libra.ro/v1/accounts"
        headers = {"Authorization": f"Bearer {self.libra_token}"}
        resp = await self.client.get(url, headers=headers)
        resp.raise_for_status()
        data = resp.json()
        accounts = []
        for acct in data.get("data", []):
            accounts.append({
                "account": acct.get("id", ""),
                "balance": acct.get("balance", 0),
                "currency": acct.get("currency", "RON"),
            })
        return {"libra": accounts}

    async def _parse_csv(self) -> dict:
        accounts, notes = await self._read_file("balances", self.csv_path)
        result: dict = {"csv": [dict(a) for a in accounts]}
        if notes:
            result["notes"] = " ".join(notes)
        return result

    @staticmethod
    def _normalize_tx_row(row: dict) -> "dict | None":
        """One transaction as a bank API sends it."""
        if not isinstance(row, dict):
            return None
        raw_amt = row.get("amount", row.get("transactionAmount", row.get("value", "")))
        currency = row.get("currency")
        if isinstance(raw_amt, dict):
            currency = raw_amt.get("currency", currency)
            raw_amt = raw_amt.get("amount", raw_amt.get("value", ""))
        try:
            # An API number is written with a decimal point.
            amount = float(raw_amt) if isinstance(raw_amt, (int, float)) else bank_csv.parse_amount(raw_amt, ".")
        except (TypeError, ValueError):
            return None
        raw_date = (
            row.get("date")
            or row.get("bookingDate")
            or row.get("valueDate")
            or row.get("timestamp")
            or ""
        )
        raw_cat = (
            row.get("category")
            or row.get("type")
            or row.get("merchantCategory")
            or "other"
        )
        return {
            "date": bank_csv.parse_date(raw_date),
            "amount": amount,
            "category": bank_csv.label(raw_cat).lower() or "other",
            "currency": str(currency or "").strip().upper(),
        }

    async def _fetch_ing_transactions(self, days: int = 30) -> list[dict]:
        url = f"https://api.ing.com/v2/transactions?days={int(days)}"
        headers = {"Authorization": f"Bearer {self.ing_client_secret}"}
        resp = await self.client.get(url, headers=headers)
        resp.raise_for_status()
        data = resp.json()
        rows = data.get("transactions", data.get("data", [])) if isinstance(data, dict) else []
        out: list[dict] = []
        for item in rows if isinstance(rows, list) else []:
            parsed = BalanceReaderPlugin._normalize_tx_row(item)
            if parsed is not None:
                out.append(parsed)
        return out

    async def _fetch_libra_transactions(self, days: int = 30) -> list[dict]:
        url = f"https://api.libra.ro/v1/transactions?days={int(days)}"
        headers = {"Authorization": f"Bearer {self.libra_token}"}
        resp = await self.client.get(url, headers=headers)
        resp.raise_for_status()
        data = resp.json()
        rows = data.get("data", data.get("transactions", [])) if isinstance(data, dict) else []
        out: list[dict] = []
        for item in rows if isinstance(rows, list) else []:
            parsed = BalanceReaderPlugin._normalize_tx_row(item)
            if parsed is not None:
                out.append(parsed)
        return out

    async def _collect_transactions(self, days: int = 30) -> tuple[list[dict], str]:
        if self.tx_csv_path:
            txns, _notes = await self._read_file("transactions", self.tx_csv_path)
            return list(txns), "csv"
        api_txns: list[dict] = []
        sources: list[str] = []
        if self.ing_client_id:
            try:
                ing_rows = await self._fetch_ing_transactions(days)
                if ing_rows:
                    api_txns.extend(ing_rows)
                    sources.append("ing")
            except Exception as e:
                logger.warning(f"ING transactions API failed: {e}")
        if self.libra_token:
            try:
                lib_rows = await self._fetch_libra_transactions(days)
                if lib_rows:
                    api_txns.extend(lib_rows)
                    sources.append("libra")
            except Exception as e:
                logger.warning(f"Libra transactions API failed: {e}")
        return api_txns, "+".join(sources)

    async def _total_balance(self, currency: str = "") -> float | None:
        """Sum of numeric balances across sources, or None if they aren't real, or are in
        more than one currency and none is named.

        Returns None — not 0.0 — when the balances could not actually be read.
        Zero is a claim about the owner's money ("you have nothing"); None is the
        absence of one, and only None keeps a fabricated runway from being
        computed downstream.

        This used to sum whatever `_raw_balances()` handed back, ignoring the
        `_mock`/`_degraded` markers that `degraded()` stamps on it. So a
        configured-but-failing ING/Libra source fell through to
        `degraded(MOCK_BALANCES)` and this summed the hardcoded 12450.32 + 350.00
        + 3200.00 into a real-looking 16000.32.
        """
        totals = await self._balance_totals()
        if totals is None:
            return None
        if currency:
            return totals.get(currency)
        # Lei and euros do not add up to anything.
        return next(iter(totals.values()), 0.0) if len(totals) <= 1 else None

    async def _balance_totals(self) -> dict[str, float] | None:
        """The sum of the balances in each currency, "" for one that is not stated; None when
        they could not be read."""
        try:
            raw = await self._raw_balances()
        except Exception:
            logger.warning("balance read failed — reporting unknown, not zero", exc_info=True)
            return None
        if is_degraded(raw):
            # Placeholder figures. Summing them invents money.
            return None
        totals: dict[str, float] = {}
        for accounts in raw.values():
            if not isinstance(accounts, list):
                continue
            for acct in accounts:
                if isinstance(acct, dict):
                    with contextlib.suppress(TypeError, ValueError):
                        code = str(acct.get("currency") or "").upper()
                        totals[code] = totals.get(code, 0.0) + float(acct.get("balance", 0) or 0)
        return {code: round(total, 2) for code, total in totals.items()}

    async def _compute_burn_rate(self, days: int = 30) -> dict:
        """Real burn-rate from transactions (CSV, ING API, or Libra API): monthly
        spend/income, top categories, and runway (only when real balances are
        available). Degrades honestly when no transactions source answers."""
        txns, tx_source = await self._collect_transactions(days)
        if not txns:
            return degraded(
                dict(MOCK_BURN_RATE),
                reason=("the bank returned no transactions" if self.has_transactions_source()
                        else "no transactions source configured"),
                needs=list(_TX_NEEDS),
            )

        # Window relative to the most recent transaction (deterministic + offline).
        dated = [t["date"] for t in txns if t["date"] is not None]
        if not dated:
            return degraded({}, reason="no transaction has a readable date", needs=list(_TX_NEEDS))
        cutoff = max(dated) - timedelta(days=days)
        window = [t for t in txns if t["date"] is not None and t["date"] >= cutoff]
        # One currency per figure: the one most transactions are in.
        used = [t.get("currency") or "" for t in window]
        currency = max(sorted(set(used)), key=used.count)
        others = sorted(set(used) - {currency})
        window = [t for t in window if (t.get("currency") or "") == currency]

        spend = sum(-t["amount"] for t in window if t["amount"] < 0)
        income = sum(t["amount"] for t in window if t["amount"] > 0)
        scale = 30.0 / days if days else 1.0
        monthly_spend = round(spend * scale, 2)
        monthly_income = round(income * scale, 2)

        cats: dict = defaultdict(float)
        for t in window:
            if t["amount"] < 0:
                cats[t["category"]] += -t["amount"]
        top_categories = {
            k: round(v, 2)
            for k, v in sorted(cats.items(), key=lambda kv: kv[1], reverse=True)[:4]
        }

        # CONFIGURED is not the same as READ. This used to gate on "is a balance
        # source set up?", so an ING/Libra source that was configured but failing
        # still produced a runway — computed from the mock balances the failed read
        # fell through to, and returned with "mock": False.
        balance_configured = bool(self.ing_client_id or self.libra_token or self.csv_path)
        totals = await self._balance_totals() if balance_configured else None
        total_balance = (totals or {}).get(currency)
        # With one of the two currencies not stated there is a runway only if they are the same.
        assumed = totals is not None and len(totals) == 1 and currency not in totals and "" in (currency, *totals)
        if assumed or (totals and not currency and total_balance is not None):
            assumed, total_balance = True, next(iter(totals.values())) if len(totals) == 1 else None

        result = {
            "monthly_spend": monthly_spend,
            "monthly_income": monthly_income,
            # Only ever from real money. None means "not known", and every caller
            # already treats None as "don't show a runway".
            "runway_months": (
                round(max(total_balance, 0.0) / monthly_spend, 1)      # money owed pays for nothing
                if total_balance is not None and monthly_spend > 0
                else None
            ),
            "top_categories": top_categories,
            # The spend/income/categories above ARE real — they come from the
            # transactions CSV, which was read successfully to get here.
            "mock": False,
            "window_days": days,
            "undated": len(txns) - len(dated),      # left out: no month can be given to them
            "transactions": len(window),
            "source": tx_source or "csv",
            "currency": currency,
        }
        if total_balance is not None and assumed:
            result["runway_currency_assumed"] = True
        if others:
            result["other_currencies"] = others
        if total_balance is None:
            # Say why there is no runway, so the gap reads as a known gap rather
            # than as a number the owner failed to notice was missing.
            result["runway_unavailable"] = (
                "balances unavailable" if balance_configured and totals is None
                else "the balances are not in the currency of the spending" if balance_configured
                else "no balance source configured"
            )
        return result

    async def finance_view(self) -> dict:
        """The accounts for the Finance page: real ones, or none and the reason."""
        data = await self.get_balances()
        problem = data.get("_degraded") if is_degraded(data) else None
        accounts = [] if problem else [
            {"source": source, "account": a["account"], "balance": a["balance"], "currency": a["currency"]}
            for source, rows in data.items() if isinstance(rows, list) for a in rows
        ]
        return {
            "configured": self.available(),
            "read": problem is None,
            "reason": (problem or {}).get("reason", ""),
            "note": str(data.get("notes") or "") if problem is None else "",
            "accounts": accounts,
        }

    async def spending_by_month(self, months: int = 3) -> dict:
        """Spending and income of the newest calendar months the transactions cover:
        ``{"months": {"2026-12": {"RON": {"spent", "income", "categories"}}}, "newest",
        "notes"}``. Raises when the transactions cannot be read."""
        self._refresh_paths()
        notes: list[str] = []
        if self.tx_csv_path:
            txns, notes = await self._read_file("transactions", self.tx_csv_path)
        else:
            txns, _source = await self._collect_transactions(31 * months)
            notes = bank_csv.unstated_currency(txns)
        by_month: dict = {}
        newest = None
        for t in txns:
            if t["date"] is None:
                continue
            newest = max(newest or t["date"], t["date"])
            row = by_month.setdefault(t["date"].strftime("%Y-%m"), {}).setdefault(
                t.get("currency") or "", {"spent": 0.0, "income": 0.0, "categories": defaultdict(float)})
            if t["amount"] < 0:
                row["spent"] -= t["amount"]
                row["categories"][t["category"]] -= t["amount"]
            else:
                row["income"] += t["amount"]
        return {"months": {m: by_month[m] for m in sorted(by_month, reverse=True)[:months]},
                "newest": newest, "notes": list(notes)}

    async def chat_facts(self, *, balances: bool, spending: bool) -> tuple[str, bool]:
        """What a chat turn is told about the owner's money: ``(text, whether it holds
        figures)``. A source that is not set or cannot be read is said, with no figures."""
        parts: list[str] = []
        figures = False
        if balances and self.available():
            view = await self.finance_view()
            if view["read"] and view["accounts"]:
                figures = True
                parts.append("Bank balances, account numbers masked"
                             f"{await self._file_day(self.csv_path, view['accounts'])}:")
                parts += [f"- {bank_csv.label(a['account'])} ({a['source']}): {_money(a['balance'], a['currency'])}"
                          for a in view["accounts"]]
                if view["note"]:
                    parts.append(view["note"])
            else:
                parts.append("Bank balances could not be read, so there are no figures. Reason to give the owner: "
                             f"{view['reason'] or 'the bank returned no accounts'}.")
        elif balances:
            parts.append("Bank balances are not connected: no balances export or bank is set (Settings, Plugins).")
        if spending and self.has_transactions_source():
            text, found = await self._spending_facts()
            parts.append(text)
            figures = figures or found
        elif spending:
            parts.append("Spending is not connected: no transactions export is set "
                         "(Settings, Plugins, transactions CSV).")
        return "\n".join(parts), figures

    async def _file_day(self, path: str, accounts: list[dict]) -> str:
        if not path or any(a["source"] != "csv" for a in accounts):
            return ""
        found = await asyncio.to_thread(bank_csv.signature, path)
        return f", from the export file saved on {owner_clock.shown(found[1] / 1e9, '%Y-%m-%d')}" if found else ""

    async def _spending_facts(self) -> tuple[str, bool]:
        try:
            data = await self.spending_by_month()
        except bank_csv.BankFileError as e:
            return (f"Transactions could not be read, so there are no spending figures. Reason to give the owner: {e}.",
                    False)
        except Exception:
            logger.warning("transactions not read", exc_info=True)
            return "Transactions could not be read, so there are no spending figures.", False
        if not data["months"]:
            return ("There are no spending figures: no transaction with a readable date was returned. "
                    + " ".join(data["notes"])).strip(), False
        now = owner_clock.at()
        lines = [f"Spending and income from the bank transactions (today is {now:%Y-%m-%d}; "
                 f"the newest transaction is from {data['newest']:%Y-%m-%d}):"]
        this_month = f"{now:%Y-%m}"
        if this_month not in data["months"]:
            lines.append(f"- {this_month} (this month): no transactions in the export")
        for month, currencies in data["months"].items():
            for code, row in sorted(currencies.items()):
                top = sorted(row["categories"].items(), key=lambda kv: kv[1], reverse=True)[:4]
                named = ("; most on " + ", ".join(f"{k} {v:,.2f}" for k, v in top)) if top else ""
                lines.append(f"- {month}{' (this month)' if month == this_month else ''}: "
                             f"spent {_money(row['spent'], code)}, received {_money(row['income'], code)}{named}")
        burn = await self.get_burn_rate()
        if not is_degraded(burn):
            runway = burn.get("runway_months")
            lines.append(f"- last {burn['window_days']} days of the export: spent "
                         f"{_money(burn['monthly_spend'], burn['currency'])}, received "
                         f"{_money(burn['monthly_income'], burn['currency'])}"
                         + (f"; runway {runway} months" if runway is not None else "")
                         + (", if the balances and the transactions are in the same currency, which the files do not say"
                            if runway is not None and burn.get("runway_currency_assumed") else ""))
        return "\n".join([*lines, *data["notes"]]), True

    async def close(self):
        await self.client.close()
