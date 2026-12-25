"""Tests for Gecko BalanceReaderPlugin."""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'agents'))

import asyncio
from datetime import datetime
from types import SimpleNamespace

import pytest
from agents.core.llm.base import LLMBackend
from agents.core.plugins.balance import BalanceReaderPlugin, MOCK_BALANCES, MOCK_BURN_RATE


@pytest.fixture
def empty_plugin():
    return BalanceReaderPlugin()


@pytest.fixture
def configured_plugin():
    return BalanceReaderPlugin(ing_client_id="test-id", ing_client_secret="test-secret")


class TestInit:
    def test_init_unconfigured(self, empty_plugin):
        assert empty_plugin.available() is False

    def test_init_configured(self, configured_plugin):
        assert configured_plugin.available() is True

    async def test_close(self, empty_plugin):
        await empty_plugin.close()


class TestGetBalances:
    async def test_get_balances_mock(self, empty_plugin):
        data = await empty_plugin.get_balances()
        assert data.get("mock") is True
        assert "ing" in data
        assert "libra" in data
        assert len(data["ing"]) > 0
        assert data["ing"][0]["currency"] == "RON"

    async def test_get_balances_with_ing_configured(self):
        plugin = BalanceReaderPlugin(ing_client_id="id", ing_client_secret="secret")
        data = await plugin.get_balances()
        assert "ing" in data or "mock" in data

    async def test_get_balances_network_error(self):
        plugin = BalanceReaderPlugin(libra_token="bad-token")
        data = await plugin.get_balances()
        assert data.get("mock") is True


class TestGetSummary:
    async def test_get_summary_mock(self, empty_plugin):
        summary = await empty_plugin.get_summary()
        assert "mock" in summary.lower() or "ING" in summary or "LIBRA" in summary


class TestBurnRate:
    async def test_get_burn_rate_mock(self, empty_plugin):
        br = await empty_plugin.get_burn_rate()
        assert br.get("mock") is True
        assert "monthly_spend" in br
        assert "runway_months" in br
        assert isinstance(br["runway_months"], (int, float))

    async def test_burn_rate_has_categories(self, empty_plugin):
        br = await empty_plugin.get_burn_rate()
        cats = br.get("top_categories", {})
        assert len(cats) > 0
        assert isinstance(cats, dict)


class TestCsvImport:
    async def test_parse_csv_missing_file(self):
        plugin = BalanceReaderPlugin(csv_path="nonexistent.csv")
        data = await plugin.get_balances()
        assert data.get("mock") is True


class TestAccountMasking:
    async def test_balances_mask_account_numbers(self, empty_plugin):
        data = await empty_plugin.get_balances()
        for acct in data["ing"]:
            assert acct["account"].startswith("…")
            assert "1234567890" not in acct["account"]
            assert "0987654321" not in acct["account"]
        # currency and balance survive the masking copy
        assert data["ing"][0]["currency"] == "RON"

    async def test_summary_does_not_leak_full_iban(self, empty_plugin):
        summary = await empty_plugin.get_summary()
        assert "RO12INGB1234567890" not in summary
        assert "RO12INGB0987654321" not in summary
        assert "…7890" in summary  # masked tail still identifies the account


# ── runway must never be computed from placeholder money ──────────────────────
#
# `_compute_burn_rate` gated the runway on `have_real_balances`, which only asked
# whether a balance source was CONFIGURED. So an ING/Libra source that was set up
# but failing at runtime still produced a runway: `_raw_balances()` swallowed the
# error, fell through to `degraded(MOCK_BALANCES)`, and `_total_balance()` summed
# the hardcoded 12450.32 + 350.00 + 3200.00 into a real-looking 16000.32 —
# ignoring the `_mock`/`_degraded` markers `degraded()` had just stamped on it.
# The owner was then told their runway in months, from money that does not exist,
# in a payload that said `"mock": False`.

import pytest

from agents.core.plugins.balance import MOCK_BALANCES, BalanceReaderPlugin


def _plugin(**kw):
    """A plugin with no HTTP client — every test here stubs the fetch it needs."""
    p = BalanceReaderPlugin.__new__(BalanceReaderPlugin)
    p.ing_client_id = kw.get("ing_client_id", "")
    p.ing_client_secret = kw.get("ing_client_secret", "")
    p.libra_token = kw.get("libra_token", "")
    p.csv_path = kw.get("csv_path", "")
    p.tx_csv_path = kw.get("tx_csv_path", "")
    p.client = None
    return p


@pytest.mark.asyncio
async def test_total_balance_is_unknown_when_a_configured_source_fails():
    """None, not 0.0 and not the mock sum.

    Zero would be its own lie — it asserts the owner has no money. None is the
    absence of a claim, and it is what stops a runway being computed downstream.
    """
    p = _plugin(ing_client_id="id", ing_client_secret="s")

    async def boom():
        raise RuntimeError("ING API down")
    p._fetch_ing = boom

    total = await p._total_balance()
    mock_sum = round(sum(
        a["balance"] for accounts in MOCK_BALANCES.values()
        if isinstance(accounts, list) for a in accounts
    ), 2)
    assert total is None
    assert total != mock_sum, "summed the placeholder balances"
    assert total != 0.0, "reported 'no money' for 'we could not read it'"


@pytest.mark.asyncio
async def test_total_balance_sums_a_real_read():
    p = _plugin(ing_client_id="id")

    async def ok():
        return {"ing": [{"account": "x", "balance": 100.5, "currency": "RON"},
                        {"account": "y", "balance": 200.0, "currency": "RON"}]}
    p._fetch_ing = ok
    assert await p._total_balance() == 300.5


@pytest.mark.asyncio
async def test_burn_rate_reports_no_runway_when_the_balance_read_failed(tmp_path):
    """The end-to-end regression: real transactions, dead balance API."""
    csv_file = tmp_path / "tx.csv"
    csv_file.write_text(
        "date,amount,category\n"
        "2026-07-01,-1000,food\n"
        "2026-07-10,-500,transport\n"
        "2026-07-15,3000,salary\n"
    )
    p = _plugin(ing_client_id="id", ing_client_secret="s", tx_csv_path=str(csv_file))

    async def boom():
        raise RuntimeError("ING API down")
    p._fetch_ing = boom

    out = await p.get_burn_rate(days=30)

    # The spend/income ARE real — they came from the CSV, which read fine.
    assert out["monthly_spend"] == 1500.0
    assert out["monthly_income"] == 3000.0
    assert out["mock"] is False
    # But the runway is not invented, and the gap is named.
    assert out["runway_months"] is None
    assert out["runway_unavailable"] == "balances unavailable"


@pytest.mark.asyncio
async def test_burn_rate_gives_a_runway_when_the_balances_are_real(tmp_path):
    """The honest happy path still works — this is not a blanket suppression."""
    csv_file = tmp_path / "tx.csv"
    csv_file.write_text("date,amount,category\n2026-07-01,-1000,food\n")
    p = _plugin(ing_client_id="id", tx_csv_path=str(csv_file))

    async def ok():
        return {"ing": [{"account": "x", "balance": 5000.0, "currency": "RON"}]}
    p._fetch_ing = ok

    out = await p.get_burn_rate(days=30)
    assert out["monthly_spend"] == 1000.0
    assert out["runway_months"] == 5.0
    assert "runway_unavailable" not in out


@pytest.mark.asyncio
async def test_burn_rate_names_the_gap_when_no_balance_source_is_configured(tmp_path):
    """Distinct from a failed read: nothing was ever set up. Both give no runway,
    but the owner needs to know which one it is to act on it."""
    csv_file = tmp_path / "tx.csv"
    csv_file.write_text("date,amount,category\n2026-07-01,-1000,food\n")
    p = _plugin(tx_csv_path=str(csv_file))

    out = await p.get_burn_rate(days=30)
    assert out["runway_months"] is None
    assert out["runway_unavailable"] == "no balance source configured"


@pytest.mark.asyncio
async def test_burn_rate_fetches_ing_api_transactions_when_csv_absent():
    p = _plugin(ing_client_id="ing-id", ing_client_secret="ing-sec")

    async def ok_balances():
        return {"ing": [{"account": "RO12INGB00009999", "balance": 6000.0, "currency": "RON"}]}

    async def ok_tx(days=30):
        return [
            BalanceReaderPlugin._normalize_tx_row(
                {"bookingDate": "2026-11-10", "transactionAmount": {"amount": "-1200.00"}, "category": "housing"}
            ),
            BalanceReaderPlugin._normalize_tx_row(
                {"bookingDate": "2026-11-18", "transactionAmount": {"amount": "-800.00"}, "category": "food"}
            ),
            BalanceReaderPlugin._normalize_tx_row(
                {"bookingDate": "2026-11-25", "transactionAmount": {"amount": "5000.00"}, "category": "salary"}
            ),
        ]

    p._fetch_ing = ok_balances
    p._fetch_ing_transactions = ok_tx

    out = await p.get_burn_rate(days=30)
    assert out["mock"] is False
    assert out["source"] == "ing"
    assert out["monthly_spend"] == 2000.0
    assert out["monthly_income"] == 5000.0
    assert out["top_categories"] == {"housing": 1200.0, "food": 800.0}
    assert out["runway_months"] == 3.0


@pytest.mark.asyncio
async def test_burn_rate_fetches_libra_api_transactions_and_degrades_honestly_on_api_error():
    p = _plugin(libra_token="libra-tok")

    async def dead_balances():
        raise RuntimeError("Libra balances endpoint timeout")

    async def ok_libra_tx(days=30):
        return [
            BalanceReaderPlugin._normalize_tx_row({"date": "2026-11-20", "amount": -600.0, "type": "utilities"}),
        ]

    p._fetch_libra = dead_balances
    p._fetch_libra_transactions = ok_libra_tx

    out = await p.get_burn_rate(days=30)
    assert out["mock"] is False
    assert out["source"] == "libra"
    assert out["monthly_spend"] == 600.0
    assert out["runway_months"] is None
    assert out["runway_unavailable"] == "balances unavailable"

    # When the transactions API itself fails and no CSV exists, burn-rate degrades honestly to mock.
    async def dead_libra_tx(days=30):
        raise RuntimeError("Libra transactions endpoint down")

    p._fetch_libra_transactions = dead_libra_tx
    degraded_out = await p.get_burn_rate(days=30)
    assert degraded_out["mock"] is True


# ── a normal bank or Excel export ─────────────────────────────────────────────

def _file(tmp_path, name, text, encoding="utf-8"):
    path = tmp_path / name
    path.write_bytes(text.encode(encoding))
    return str(path)


async def test_a_decimal_comma_is_not_read_as_a_thousands_mark(tmp_path):
    path = _file(tmp_path, "tx.csv", 'date,amount,category\n2026-12-02,"-45,90",food\n')
    out = await BalanceReaderPlugin(tx_csv_path=path).get_burn_rate()
    assert out["mock"] is False
    assert out["monthly_spend"] == 45.90


async def test_a_semicolon_balances_file_gives_the_account_and_amount(tmp_path):
    path = _file(tmp_path, "bal.csv", "account;balance;currency\nRO49AAAA1B31007593840000;12.450,32;RON\n")
    assert await BalanceReaderPlugin(csv_path=path).get_balances() == {
        "csv": [{"account": "…0000", "balance": 12450.32, "currency": "RON"}]}


@pytest.mark.parametrize("text,encoding", [
    ("account,balance,currency\nRO49AAAA1B31007593840000,12450.32,EUR\n", "utf-8-sig"),
    ('IBAN;Sold disponibil;Valută\n"RO49 AAAA 1B31 0075 9384 0000";"12 450,32";EUR\n', "cp1250"),
    ("sep=;\r\nCont;Sold curent (EUR)\r\nRO49AAAA1B31007593840000;12.450,32\r\nTotal;12.450,32\r\n", "utf-8"),
    ("Account Number\tBalance\nRO49AAAA1B31007593840000\t€12,450.32\n", "utf-16"),
    ("Extras de cont\nTitular;SC Exemplu SRL\n\nCont;Sold;Moneda\nRO49AAAA1B31007593840000;12450,32;EUR\n", "utf-8"),
])
async def test_the_shapes_banks_and_excel_export_read_the_same(tmp_path, text, encoding):
    data = await BalanceReaderPlugin(csv_path=_file(tmp_path, "b.csv", text, encoding)).get_balances()
    assert data.pop("notes", "") in ("", "1 line left out: a total, not an account.")
    assert data == {"csv": [{"account": "…0000", "balance": 12450.32, "currency": "EUR"}]}


@pytest.mark.parametrize("name,text,why", [
    ("bal.csv", "account;total money\nA1;10\n", 'bal.csv has no "balance" column'),
    ("bal.csv", "name;balance\nA1;10\n", 'bal.csv has no "account" column'),
    ("bal.csv", "account;balance\nA1;ten\n", 'line 2: the "balance" column is not a readable amount'),
    ("bal.csv", "account;balance\nA1;\n", 'line 2: the "balance" column is not a readable amount'),
    ("bal.csv", "account;balance\nA1;1.234\n", "can be read two ways"),
    ("bal.csv", "account,balance,currency\nA1,12450,32,RON\n", "line 2 has more columns than the header"),
    ("bal.csv", "account,balance,currency\nA1,12450,32\n", 'line 2: the "balance" column can be read two ways'),
    ("bal.csv", "account,balance,currency,notes\nA1,12450,32,RON,\n", "can be read two ways"),
    ("bal.csv", "Cont,Sold,Data\nA1,12450,32\n", "can be read two ways"),
    ("bal.csv", "Cont,Sold,Data\nA1,12450,5\n", "can be read two ways"),
    ("bal.csv", "account,balance,currency\nA1,12,450.32\n", "can be read two ways"),
    ("bal.csv", "account,balance,currency\nA1,10.50,RON\nA2,12450,32,\n", "line 3 has more columns than the header"),
    ("bal.csv", "account;balance;currency\nA1;10;food\n", 'line 2: the "currency" column does not hold a currency'),
    ("bal.csv", "account;balance\nA1;10\nA1;20\n", "line 3: the same account appears twice"),
    ("bal.csv", 'account;balance\n"A1;10\nA2;20\n', "a quote is not closed"),
    ("bal.csv", "account;balance\n", "no accounts under them"),
    ("bal.csv", "", "bal.csv is empty"),
    ("bal.csv", "PK\x03\x04rest", "save it from Excel as CSV"),
    ("bal.csv", "date;account;amount\n2026-12-01;A1;-5,00\n", "transactions CSV setting"),
])
async def test_a_file_that_cannot_be_read_names_the_file_and_the_column(tmp_path, name, text, why):
    plugin = BalanceReaderPlugin(csv_path=_file(tmp_path, name, text))
    data = await plugin.get_balances()
    assert why in data["_degraded"]["reason"]
    assert "no balance source configured" not in data["_degraded"]["reason"]
    assert [v for v in data.values() if isinstance(v, list)] == []       # no accounts at all, no 0.0
    assert await plugin._total_balance() is None
    # The Plugins page stops calling it live, until the file or the path changes.
    assert why in plugin.degradation_info()["reason"]
    plugin.csv_path = _file(tmp_path, "good.csv", "account;balance\nA1;10\n")
    assert plugin.degradation_info() is None


async def test_a_missing_file_and_an_oversized_one_are_named(tmp_path, monkeypatch):
    from agents.core.plugins import bank_csv
    data = await BalanceReaderPlugin(csv_path=str(tmp_path / "gone.csv")).get_balances()
    assert data["_degraded"]["reason"] == "the file gone.csv was not found"
    monkeypatch.setattr(bank_csv, "MAX_BYTES", 10)
    big = _file(tmp_path, "big.csv", "account;balance\nA1;10\n")
    assert "big.csv is larger than" in (await BalanceReaderPlugin(csv_path=big).get_balances())["_degraded"]["reason"]


async def test_one_unreadable_transaction_refuses_the_file_instead_of_a_smaller_total(tmp_path):
    path = _file(tmp_path, "tx.csv", "date;amount\n2026-12-01;-10,00\n2026-12-02;-1O,00\n")
    out = await BalanceReaderPlugin(tx_csv_path=path).get_burn_rate()
    assert out["_degraded"]["reason"] == 'tx.csv, line 3: the "amount" column is not a readable amount'
    assert "monthly_spend" not in out


_REVOLUT = "Type,Product,Started Date,Completed Date,Description,Amount,Fee,Currency,State,Balance\n"
_AMBIGUOUS_DATES = "Date,Description,Amount\n12/01/2026,STORE,-45.90\n12/05/2026,PAY,1000.00\n12/10/2026,RENT,-500.00\n"


@pytest.mark.parametrize("text,why", [
    ("date,amount,category,currency\n2026-12-02,-45,90,food\n", 'line 2: the "amount" column can be read two ways'),
    ("date,amount,category\n2026-12-02,-45,90\n", "can be read two ways"),
    ("date,debit,credit\n2026-12-02,45,90\n", "can be read two ways"),
    ("date;debit;credit\n2026-12-02;45;90\n", 'an amount in both the "debit" column and the "credit" column'),
    ("date;amount;currency\n2026-12-02;-45;food\n", 'the "currency" column does not hold a currency'),
    (_AMBIGUOUS_DATES, 'the "Date" column can be read day first or month first'),
    (_AMBIGUOUS_DATES.replace("/", "-"), "can be read day first or month first"),
    ("Date;Amount\n13/12/2026;-1.00\n12/14/2026;-2.00\n", "dates written day first and others month first"),
    ("Date;Description;Amount\n2026-12-01;Shop;-45,90\n2026-12-02;Shop;-4,10\n2026-12-31;Total;-50,00\n",
     "line 4 may be a transaction or the total of the others"),
    # one bare Total for each month: neither is the sum of all the others
    ("Data;Descriere;Debit;Credit\n2026-11-05;Lidl;45,90;\n2026-11-30;Total;45,90;\n2026-12-05;Profi;10,00;\n"
     "2026-12-06;Mega;1,00;\n2026-12-31;Total;11,00;\n", "line 3 may be a transaction or the total of the others"),
    ("Data;Suma;Descriere\n2026-12-01;-45,90;Lidl\n2026-12-01;-4,10;Mega\n2026-12-02;-3,00;Mega\n"
     "2026-12-01;-50,00;Total\n", "line 5 may be a transaction or the total of the others"),
    # signs that do not say which way the money went
    ("Data;Debit;Credit\n2026-12-01;45,90;\n2026-12-02;-10,00;\n", '"Debit" column has amounts with a minus'),
    ("Data;Debit;Credit\n2026-12-01;45,90;\n2026-12-02;;-10,00\n", '"Credit" column has amounts with a minus'),
    ("Date;Amount;Description\n2026-12-01;45,90;Lidl\n2026-12-02;10,00;Mega\n", "spending cannot be told from income"),
    ("Date;Type;Amount\n2026-12-01;Debit;45,90\n2026-12-02;Fee;5,00\n", 'the "Type" column says "Fee" on line 3, which does not say debit or credit'),
    (_REVOLUT + "TRANSFER,Current,2026-12-03,,To X,-500.00,0.00,RON,REVERTED,\n", "no transactions under them that went"),
])
async def test_a_file_that_can_be_read_two_ways_gives_no_figure(tmp_path, text, why):
    plugin = BalanceReaderPlugin(tx_csv_path=_file(tmp_path, "tx.csv", text))
    out = await plugin.get_burn_rate()
    assert why in out["_degraded"]["reason"]
    assert "monthly_spend" not in out
    said, read = await plugin._spending_facts()
    assert why in said and not read


@pytest.mark.parametrize("text,want", [
    # a comma file whose amounts have a point is not in doubt, nor is a next column of plain numbers
    ("date,amount,balance\n2026-12-02,-45,90\n2026-12-03,-12.50,77.5\n", [(12, 2, -45.0), (12, 3, -12.5)]),
    ("date,amount,category\n2026-12-02,-1000,food\n", [(12, 2, -1000.0)]),
    ('date,amount,category\n2026-12-02,"-45,90",12\n', [(12, 2, -45.9)]),
    # one day above 12, a decimal comma or a Romanian column settles the order of every date
    ("Date,Amount\n12/01/2026,-1.00\n12/15/2026,-2.00\n", [(12, 1, -1.0), (12, 15, -2.0)]),
    ("Date,Amount\n01/12/2026,-1.00\n15/12/2026,-2.00\n", [(12, 1, -1.0), (12, 15, -2.0)]),
    ("Date;Amount\n01/12/2026;-1,00\n", [(12, 1, -1.0)]),
    ("Data;Suma\n01/12/2026;-1.00\n", [(12, 1, -1.0)]),
    # month names
    ("Date;Amount\n2 Dec 2026;-1,00\n03 decembrie 2026;-2,00\nDec 4, 2026;-3,00\n",
     [(12, 2, -1.0), (12, 3, -2.0), (12, 4, -3.0)]),
])
def test_what_settles_an_amount_or_a_date_order(tmp_path, text, want):
    from agents.core.plugins.bank_csv import read_transactions
    rows, _notes = read_transactions(_file(tmp_path, "tx.csv", text))
    assert [(t["date"].month, t["date"].day, t["amount"]) for t in rows] == want


def test_a_payee_or_an_account_called_total_is_kept_and_what_is_left_out_is_said(tmp_path):
    from agents.core.plugins.bank_csv import read_balances, read_transactions
    rows, notes = read_transactions(_file(tmp_path, "tx.csv", (
        "Date;Description;Amount\n2026-12-01;Shop;-45,90\n;Total Energies;-100,00\n;Total Energies;-7,00\n"
        "2026-12-03;Total;-20,00\n2026-12-04;Sold final;900,00\nTotal 5 tranzactii;;-172,90\n")))
    assert [t["amount"] for t in rows] == [-45.9, -100.0, -7.0, -20.0]
    assert any(n.startswith("2 of 4 transactions have no date") for n in notes)
    assert any(n.startswith("2 lines left out") for n in notes)
    accounts, _ = read_balances(_file(tmp_path, "bal.csv", "Cont;Sold\nTotal economii;5,00\nA2;1,00\nTotal;6,00\n"))
    assert [a["balance"] for a in accounts] == [5.0, 1.0]


def test_a_payment_to_a_shop_called_total_is_named_in_a_note(tmp_path):
    from agents.core.plugins.bank_csv import read_transactions
    _rows, notes = read_transactions(_file(tmp_path, "tx.csv", (
        "Date;Description;Amount\n2026-12-01;Lidl;-45,90\n2026-12-03;Total;-20,00\n")))
    assert "1 line called Total, counted as a payment to a shop of that name." in notes


def test_a_card_export_with_purchases_as_positive_amounts_is_pointed_out(tmp_path):
    from agents.core.plugins.bank_csv import read_transactions
    _rows, notes = read_transactions(_file(tmp_path, "tx.csv", (
        "Date;Description;Amount\n2026-12-01;Lidl;45,90\n2026-12-03;Profi;20,00\n2026-12-04;Payment;-65,90\n")))
    assert any("the wrong way round" in note for note in notes)


@pytest.mark.parametrize("text,balances", [
    ("Cont;Sold;D/C\nRO49AAAA1B31007593840000;1.250,00;D\nA2;10,00;C\n", [-1250.0, 10.0]),
    ("Cont;Sold;Sens\nA1;-1.250,00;Debitor\nA2;0,00;\n", [-1250.0, 0.0]),
    ("Account,Balance,Debit/Credit Indicator\nA1,1250.00,DR\nA2,10.00,CR\n", [-1250.0, 10.0]),
    ("Cont;Sold;Tip sold (D/C)\nA1;1.250,00;D\n", [-1250.0]),
    ("Account;Type;Balance\nA1;Current;5,00\nA2;Deposit;6,00\n", [5.0, 6.0]),
])
def test_a_debit_balance_is_money_owed(tmp_path, text, balances):
    from agents.core.plugins.bank_csv import read_balances
    accounts, _ = read_balances(_file(tmp_path, "bal.csv", text))
    assert [a["balance"] for a in accounts] == balances


@pytest.mark.parametrize("text,why", [
    ("Cont;Sold;D/C\nA1;1.250,00;X\n", 'line 2: the "D/C" column says "X", which does not say debit or credit'),
    ("Cont;Sold;D/C\nA1;1.250,00;\n", 'line 2: the "D/C" column is empty'),
    ("Cont;Sold;D/C\nA1;-1.250,00;C\n", 'line 2: the "D/C" column says credit while the balance is negative'),
    ("Account;Type;Balance\nVisa;Credit;1.250,00\n", 'line 2: the "Type" column has a word for debit or credit'),
])
async def test_a_balance_that_may_be_a_debt_gives_no_figure(tmp_path, text, why):
    plugin = BalanceReaderPlugin(csv_path=_file(tmp_path, "bal.csv", text))
    said, figures = await plugin.chat_facts(balances=True, spending=False)
    assert why in said and "1,250" not in said and not figures


def test_a_card_or_a_loan_with_a_positive_balance_is_pointed_out(tmp_path):
    from agents.core.plugins.bank_csv import read_balances
    _, notes = read_balances(_file(tmp_path, "bal.csv", "Cont;Tip cont;Sold\nA1;Card de credit;1.250,00\nA2;Curent;1,00\nTotal;;1.251,00\n"))
    assert notes[1:] == ["1 line left out: a total, not an account.",
                         "1 line named as a credit card or a loan: a positive balance there may be money owed, "
                         "not money in the account."]


async def test_an_undated_transaction_is_not_counted_in_a_month(tmp_path):
    text = f"date;amount\n{datetime.now():%Y-%m}-01;-10,00\n;-99,00\n"
    plugin = BalanceReaderPlugin(tx_csv_path=_file(tmp_path, "tx.csv", text))
    out = await plugin.get_burn_rate()
    assert (out["monthly_spend"], out["undated"]) == (10.0, 1)
    assert "1 of 2 transactions have no date" in (await plugin._spending_facts())[0]


@pytest.mark.parametrize("text", [
    "Data;Debit;Credit;Valuta\n01.12.2026;45,90;;RON\n02.12.2026;;1.000,50;RON\nTotal;45,90;1.000,50;\n",
    "Date,Type,Amount\n12/01/2026,Debit,45.90\n12/15/2026,Credit,\"1,000.50\"\n",
    "Data tranzactiei;Suma\n01.12.2026;-45,90 RON\n02.12.2026;+1.000,50 RON\n",
    "Date;Amount\n2026-12-01 10:22:33;(45,90)\n2026-12-02 08:00:00;1 000,50\n",
    # a bank that writes its debits with a minus, whatever stands in the cell it does not use
    "Data;Descriere;Debit;Credit\n2026-12-01;Lidl;-45,90;0,00\n2026-12-02;Salariu;0,00;1.000,50\n",
    "Data;Descriere;Debit;Credit\n2026-12-01;Lidl;-45,90;\n2026-12-02;Salariu;;1.000,50\nTotal;;45,90;1.000,50\n",
    "Date,Description,Debit,Credit\n2026-12-01,Lidl,-45.90,0.00\n2026-12-02,Pay,0.00,1000.50\n",
    "Date,Money Out,Money In\n2026-12-01,-45.90,0\n2026-12-02,0,1000.50\n",
    "Data;Debit;Credit\n2026-12-01;RON -45,90;-\n2026-12-02;-;RON 1.000,50\n",
    "Data;Debit;Credit\n2026-12-01;45,90-;0,00\n2026-12-02;0,00;1.000,50\n",
    "Data;Debit;Credit\n2026-12-01;\u201345,90;0,00\n2026-12-02;0,00;1.000,50\n",
    "Data;Debit;Credit\n2026-12-01;(45,90);0,00\n2026-12-02;0,00;1.000,50\n",
    # the same with one column of amounts and a debit or credit mark
    "Data;Suma;D/C\n2026-12-01;45,90;D\n2026-12-02;1.000,50;C\n",
    "Data;Suma;Sens\n2026-12-01;-45,90;Debitor\n2026-12-02;1.000,50;Creditor\n",
    "Data;Suma;Debit (D) / Credit (C)\n2026-12-01;45,90;D\n2026-12-02;1.000,50;C\n",
    "Date;Amount;Sign\n2026-12-01;45,90;-\n2026-12-02;1.000,50;+\n",
])
async def test_spending_and_income_columns_banks_use(tmp_path, text):
    out = await BalanceReaderPlugin(tx_csv_path=_file(tmp_path, "tx.csv", text)).get_burn_rate()
    assert (out["monthly_spend"], out["monthly_income"], out["transactions"]) == (45.90, 1000.50, 2)


@pytest.mark.parametrize("text,spent,note", [
    (_REVOLUT + "CARD_PAYMENT,Current,2026-12-01 10:00:00,2026-12-02 10:00:00,Lidl,-45.90,0.00,RON,COMPLETED,954.10\n"
     "TRANSFER,Current,2026-12-03 10:00:00,,To X,-500.00,0.00,RON,REVERTED,\n"
     "CARD_PAYMENT,Current,2026-12-03 11:00:00,,Y,-7.00,0.00,RON,DECLINED,\n",
     45.90, "2 lines left out: the bank says the payment was reverted, declined or cancelled."),
    ("Data;Suma;Stare\n2026-12-01;-45,90;Finalizat\n2026-12-02;-9,00;Anulată\n2026-12-02;-8,00;Respinsă\n"
     "2026-12-02;-7,00;Eșuat\n", 45.90, "3 lines left out: the bank says"),
    ("Date;Amount;Transaction status\n2026-12-01;-40,90;Booked\n2026-12-02;-5,00;Pending\n", 45.90,
     "1 line still pending, counted in the figures."),
    ("Date;Amount;State;Status\n2026-12-01;-45,90;CA;Posted\n2026-12-02;-5,00;NY;Declined\n", 45.90, "1 line left out: the bank"),
    # the running balance shows whether the bank took the fee on top of the amount
    (_REVOLUT + "CARD_PAYMENT,Current,2026-12-01,2026-12-01,Lidl,-45.90,0.00,RON,COMPLETED,954.10\n"
     "ATM,Current,2026-12-02,2026-12-02,Cash,-100.00,5.00,RON,COMPLETED,849.10\n",
     150.90, "1 line with a fee: the fee is counted with the amount."),
    ("Date;Amount;Fee;Balance\n2026-12-02;-100,00;5,00;849,10\n2026-12-01;-45,90;0,00;954,10\n",
     150.90, "the fee is counted with the amount"),
    ("Date;Amount;Fee\n2026-12-01;-45,90;5,00\n", 45.90, "1 line with a fee: the fees are not in the figures"),
    ("Date;Amount;Comision\n2026-12-01;-45,90;inclus\n", 45.90, "fees are not in the figures"),
])
async def test_what_did_not_happen_is_not_spent_and_fees_are_counted_or_named(tmp_path, text, spent, note):
    plugin = BalanceReaderPlugin(tx_csv_path=_file(tmp_path, "tx.csv", text))
    assert (await plugin.get_burn_rate())["monthly_spend"] == spent
    assert note in (await plugin._spending_facts())[0]


def test_a_fee_the_amount_already_holds_is_not_taken_twice(tmp_path):
    from agents.core.plugins.bank_csv import read_transactions
    rows, notes = read_transactions(_file(tmp_path, "tx.csv", (
        "Date;Amount;Fee;Balance\n2026-12-01;-45,90;0,00;954,10\n2026-12-02;-105,00;5,00;849,10\n")))
    assert [t["amount"] for t in rows] == [-45.9, -105.0]
    assert not any("fee" in note for note in notes)


@pytest.mark.parametrize("text", [
    "Data;Descriere;Debit;Credit\n2026-12-01;Lidl;45,90;\n2026-12-01;RULAJ ZI;45,90;\n2026-12-02;Profi;10,00;\n"
    "2026-12-02;RULAJ ZI;10,00;\n",
    "Data;Descriere;Debit;Credit\n2026-12-01;Lidl;45,90;\n2026-12-02;Profi;10,00;\n2026-12-31;Total luna decembrie;55,90;\n",
    "Data;Descriere;Debit;Credit\n2026-12-01;Lidl;45,90;\n2026-12-02;Profi;10,00;\n2026-12-31;Total;55,90;1.000,00\n",
    "Date;Description;Amount\n2026-12-01;Balance brought forward;900,00\n2026-12-01;Lidl;-45,90\n2026-12-02;Profi;-10,00\n"
    "2026-12-31;Total for the month;-55,90\n",
])
async def test_dated_subtotals_are_left_out_and_said(tmp_path, text):
    plugin = BalanceReaderPlugin(tx_csv_path=_file(tmp_path, "tx.csv", text))
    assert (await plugin.get_burn_rate(days=60))["monthly_spend"] == 27.95       # 55.90 over 60 days, per month
    assert "left out: a total, a balance or a caption" in (await plugin._spending_facts())[0]


async def test_lei_and_euros_are_never_added_together(tmp_path):
    tx = _file(tmp_path, "tx.csv", "date;amount;currency\n2026-12-01;-100,00;RON\n2026-12-02;-50,00;RON\n"
                                   "2026-12-03;-30,00;EUR\n")
    bal = _file(tmp_path, "bal.csv", "account;balance;currency\nA1;300,00;RON\nA2;900,00;EUR\n")
    out = await BalanceReaderPlugin(csv_path=bal, tx_csv_path=tx).get_burn_rate()
    assert (out["monthly_spend"], out["currency"], out["other_currencies"]) == (150.0, "RON", ["EUR"])
    assert out["runway_months"] == 2.0


@pytest.mark.parametrize("text,value", [
    ("12.450,32", 12450.32), ("12,450.32", 12450.32), ("-45,90", -45.90), ("45,90-", -45.90),
    ("\u221245.9", -45.90), ("1'234'567.89", 1234567.89), ("1.234.567", 1234567.0), ("0.125", 0.125),
    ("12450", 12450.0), ("RON 5,00", 5.0),
])
def test_amounts_as_people_write_them(text, value):
    from agents.core.plugins.bank_csv import parse_amount
    assert parse_amount(text) == value


@pytest.mark.parametrize("text", ["1.234", "1,234", "nan", "inf", "1e5", "12.34.5", "1,23,456", "--5", "", "٣", "9" * 400])
def test_an_amount_that_is_not_certain_is_refused(text):
    from agents.core.plugins.bank_csv import parse_amount
    with pytest.raises(ValueError):
        parse_amount(text)


async def test_a_changed_file_and_a_newly_saved_path_are_read_without_a_restart(tmp_path):
    saved = {}
    plugin = BalanceReaderPlugin(get_setting=lambda key, default=None: saved.get(key, default))
    assert plugin.available() is False
    saved["plugins.gecko_csv_path"] = _file(tmp_path, "b.csv", "account;balance\nA1;10,00\n")
    assert (await plugin.get_balances())["csv"][0]["balance"] == 10.0
    _file(tmp_path, "b.csv", "account;balance\nA1;1.000,00\n")
    assert (await plugin.get_balances())["csv"][0]["balance"] == 1000.0


# ── the money agent in chat, over the real hub ────────────────────────────────

class _Model(LLMBackend):
    """Only the model call is a double; routing, prompts, memory and workflows are the hub's."""

    def __init__(self, provider, url):
        from agents.core.llm.providers import get_profile
        self.profile = get_profile(provider)
        self.base_url = url
        self.prompts = []

    async def generate(self, model, prompt, system="", max_tokens=0, temperature=0.7, **kw):
        self.prompts.append(f"{system}\n{prompt}")
        return "The bank says 12,450.32 RON."

    async def generate_stream(self, model, prompt, system="", max_tokens=0, temperature=0.7, on_token=None, **kw):
        return await self.generate(model, prompt, system)


@pytest.fixture(scope="module")
def booted(tmp_path_factory):
    from agents.core.config import JarvisConfig
    from agents.core.orchestrator import Orchestrator
    with pytest.MonkeyPatch.context() as env:
        env.setenv("JARVIS_HOME", str(tmp_path_factory.mktemp("home")))
        orch = Orchestrator(JarvisConfig())
        asyncio.run(orch.load_agents())
        orch.security = None
        yield orch


@pytest.fixture
def hub(booted, tmp_path, monkeypatch):
    """The hub with a local model, a cloud one it prefers, and a bank export."""
    month = f"{datetime.now():%Y-%m}"
    saved = {
        "plugins.gecko_csv_path": _file(
            tmp_path, "bal.csv", "Cont;Sold;Moneda\nRO49AAAA1B31007593840000;12.450,32;RON\n"),
        "plugins.gecko_tx_csv_path": _file(
            tmp_path, "tx.csv", f"Data;Suma;Categorie;Moneda\n{month}-01;-45,90;mancare;RON\n{month}-01;1.000,00;salariu;RON\n"),
    }
    real = booted.get_setting
    monkeypatch.setattr(booted, "get_setting", lambda key, default=None: saved.get(key) if key in saved
                        else real(key, default))
    monkeypatch.setitem(booted.plugins, "balance", BalanceReaderPlugin(get_setting=booted.get_setting))
    router = booted.llm_router
    local, cloud = _Model("lm-studio", "http://127.0.0.1:1234/v1"), _Model("gemini", "https://cloud.invalid")
    for name, value in {"_backend": local, "_local_available": True, "_gemini_backend": cloud,
                        "_cloud_available": True, "_cloud_fallback_mode": "always", "_claude_available": False,
                        "_compatible_backend": None}.items():
        monkeypatch.setattr(router, name, value, raising=False)
    monkeypatch.setattr(router, "check_data_handling", lambda *a, **kw: None)   # the owner accepted its terms
    booted.local, booted.cloud, booted.saved = local, cloud, saved
    booted.session_id = f"bank-{tmp_path.name}"
    return booted


def _ask(hub, text, *, stream=False, agent="gecko"):
    call = hub.handle_input_stream if stream else hub.handle_input
    return asyncio.run(call(text, channel="web", agent_override=agent))


def _figures(prompts):
    return [p for p in prompts if "12,450.32" in p or "45.90" in p]


@pytest.mark.parametrize("stream", [False, True])
def test_asking_how_much_is_in_the_account_is_answered_from_the_export_by_a_local_model(hub, stream):
    _ask(hub, "how much is in my account", stream=stream)
    assert any("…0000 (csv): 12,450.32 RON" in p for p in hub.local.prompts)
    assert not any("RO49AAAA1B31007593840000" in p for p in hub.local.prompts + hub.cloud.prompts)
    assert hub.cloud.prompts == []


def test_asking_what_i_spent_this_month_is_answered_from_the_export(hub):
    _ask(hub, "what did I spend this month")
    month = f"{datetime.now():%Y-%m}"
    assert any(f"{month} (this month): spent 45.90 RON, received 1,000.00 RON; most on mancare 45.90" in p
               for p in hub.local.prompts)
    assert hub.cloud.prompts == []


@pytest.mark.parametrize("setting,text,question,said,wrong", [
    ("gecko_tx_csv_path", "Data;Descriere;Debit;Credit;Moneda\n{m}-01;Lidl;-45,90;0,00;RON\n"
     "{m}-01;Salariu;0,00;1.000,50;RON\n", "what did I spend this month", "(this month): spent 45.90 RON, received 1,000.50 RON", "1,046.40"),
    ("gecko_tx_csv_path", _REVOLUT + "CARD_PAYMENT,Current,{m}-01,{m}-01,Lidl,-45.90,0.00,RON,COMPLETED,954.10\n"
     "TRANSFER,Current,{m}-01,,To X,-500.00,0.00,RON,REVERTED,\n",
     "what did I spend this month", "(this month): spent 45.90 RON", "545.90"),
    ("gecko_csv_path", "Cont;Sold (RON);D/C\nRO49AAAA1B31007593840000;1.250,00;D\n",
     "how much is in my account", "…0000 (csv): -1,250.00 RON", "): 1,250.00"),
])
def test_the_model_is_told_the_true_direction_of_the_money(hub, tmp_path, setting, text, question, said, wrong):
    hub.saved[f"plugins.{setting}"] = _file(tmp_path, "new.csv", text.format(m=f"{datetime.now():%Y-%m}"))
    _ask(hub, question)
    assert any(said in p for p in hub.local.prompts)
    assert not any(wrong in p for p in hub.local.prompts)


def test_a_cloud_model_gets_the_figures_only_after_the_owner_agreed(hub):
    hub.saved["llm.bank_figures_cloud_ok"] = True
    _ask(hub, "how much is in my account")
    assert _figures(hub.cloud.prompts)


def test_a_later_cloud_turn_does_not_find_the_figures_in_the_conversation(hub):
    from agents.core.llm.local_turn import NOT_KEPT_REPLY
    _ask(hub, "how much is in my account")
    kept = [t["content"] for t in asyncio.run(hub.memory.get_history(hub.session_id))]
    assert kept[-1] == NOT_KEPT_REPLY and "how much is in my account" in kept
    _ask(hub, "say hello")
    assert hub.cloud.prompts and _figures(hub.cloud.prompts) == []


@pytest.mark.parametrize("stream", [False, True])
def test_without_a_local_model_the_figures_reach_nobody_and_the_reply_says_what_to_do(hub, monkeypatch, stream):
    monkeypatch.setattr(hub.llm_router, "_local_available", False)
    reply = _ask(hub, "how much is in my account", stream=stream)
    assert "Bank figures are answered by a model on this computer only" in reply
    assert hub.cloud.prompts == [] and _figures(hub.local.prompts) == []


def test_the_finance_report_workflow_gets_the_same_figures_and_stays_local(hub):
    from agents.core.workflows.engine import WorkflowEngine
    from agents.core.workflows.registry import WorkflowRegistry
    engine = WorkflowEngine(hub)
    asyncio.run(engine.run(WorkflowRegistry().get("finance_report"), ""))
    assert any("…0000 (csv): 12,450.32 RON" in p for p in hub.local.prompts)
    # The step that writes the summary was given the figures by the first one.
    assert any("rezumat" in p and "12,450.32" in p for p in hub.local.prompts)
    assert _figures(hub.cloud.prompts) == []
    assert "12,450.32" not in repr(engine.recent())


def test_a_crew_keeps_the_figures_local_after_the_member_that_read_them(hub):
    from agents.core.workflows.hierarchical import HierarchicalManager
    asyncio.run(HierarchicalManager(hub).run("report", [{"agent": "gecko", "prompt": "how much is in my account"}]))
    assert any("Crew results" in p and "12,450.32" in p for p in hub.local.prompts)
    assert _figures(hub.cloud.prompts) == []


def test_a_guest_gets_no_figures(hub):
    from agents.core.commands import Principal
    from agents.core.orchestrator import bind_turn_principal, reset_turn_principal
    seat = bind_turn_principal(Principal(channel="telegram", sender="2", admin=False))
    try:
        _ask(hub, "how much is in my account")
    finally:
        reset_turn_principal(seat)
    assert _figures(hub.local.prompts + hub.cloud.prompts) == []


@pytest.mark.parametrize("text", ["how much is in my account", "what did I spend this month"])
def test_an_unreadable_file_adds_its_reason_and_no_figures(hub, tmp_path, text):
    hub.saved["plugins.gecko_csv_path"] = _file(tmp_path, "bad.csv", "account;total money\nA1;10\n")
    hub.saved["plugins.gecko_tx_csv_path"] = _file(tmp_path, "badtx.csv", "date;sum total\n2026-12-01;10\n")
    _ask(hub, text)
    prompts = hub.local.prompts + hub.cloud.prompts
    assert any("could not be read" in p and "column" in p for p in prompts)
    assert not any(sample in p for p in prompts for sample in ("12,450.32", "12450.32", "350.00", "8900"))


def test_with_no_export_no_sample_figure_reaches_chat(hub):
    hub.saved.update({"plugins.gecko_csv_path": "", "plugins.gecko_tx_csv_path": ""})
    _ask(hub, "how much is in my account")
    prompts = hub.local.prompts + hub.cloud.prompts
    assert prompts and not any(s in p for p in prompts for s in ("12,450.32", "12450.32", "Bank balances, account"))


@pytest.mark.parametrize("text,want", [
    ("how much is in my account", (True, False)), ("What's my balance?", (True, False)),
    ("how much money do I have", (True, False)), ("Ce sold am în conturi? Răspunde scurt.", (True, False)),
    ("câți bani am pe card?", (True, False)), ("cât am în cont", (True, False)),
    ("what did I spend this month", (False, True)), ("cât am cheltuit luna asta?", (False, True)),
    ("show me my expenses and my account balance", (True, True)), ("what is my burn rate", (False, True)),
    ("how do I balance work and family", (False, False)), ("I sold the car", (False, False)),
    ("how much time did I spend on this", (False, False)), ("cât timp am cheltuit pe asta", (False, False)),
    ("work-life balance tips", (False, False)), ("balance the load across servers", (False, False)),
    ("I spent the weekend in Rome", (False, False)), ("we spent all day", (False, False)),
    ("I have spent weeks on this", (False, False)), ("how much does my card cost per year", (False, False)),
    ("how much money do you think Elon has", (False, False)), ("câți bani câștigă un programator", (False, False)),
    ("soldul verii la Zara", (False, False)), ("ce solduri sunt la mall", (False, False)),
    ("câți bani am de plătit", (False, False)), ("how did I spend the summer holidays", (False, False)),
    ("I have spent my whole life here", (False, False)), ("how much is a flight to Rome", (False, False)),
    ("how much do I have left?", (True, False)), ("balance?", (True, False)), ("sold?", (True, False)),
    ("Care-i soldul contului", (True, False)), ("câți bani mi-au rămas", (True, False)),
    ("cât am dat pe mâncare luna asta", (False, True)), ("how much was spent this month", (False, True)),
    ("how much did I spend over the weekend", (False, True)), ("what did I spend this week", (False, True)),
    ("cât am plătit pe benzină", (False, True)), ("cheltuielile mele", (False, True)),
    ("arată-mi soldul", (True, False)), ("spune-mi soldul", (True, False)), ("vreau să văd soldul", (True, False)),
    ("poți să-mi spui soldul?", (True, False)), ("show me the balance", (True, False)),
    ("how much money is left", (True, False)), ("how much is left until payday", (True, False)),
    ("spending this month", (False, True)), ("expenses this month", (False, True)),
    ("show me the expenses for December", (False, True)), ("income last month", (False, True)),
    ("ce venit am avut luna asta", (False, True)), ("cheltuieli luna asta", (False, True)),
    ("arată-mi cheltuielile din noiembrie", (False, True)), ("cât am câștigat luna trecută", (False, True)),
    ("what did I spend on electricity this month", (False, True)),
    ("what did I spend my energy on", (False, False)), ("have we spent enough tokens", (False, False)),
    ("draft an email about my expenses policy", (False, False)), ("how much is left", (False, False)),
    ("how much pizza is left", (False, False)), ("arată-mi soldurile de la Zara", (False, False)),
    ("what is income tax this year", (False, False)), ("ce venit are un doctor pe luna", (False, False)),
])
def test_only_a_question_about_the_owners_money_reads_the_bank(text, want):
    from agents.core.plugin_gatherer import bank_question
    assert bank_question(text) == want


# ── a model server that is not on this computer ───────────────────────────────

def _real_model(hub, monkeypatch, url):
    """A real LM Studio client behind the real data-handling check, and the request bodies it sent."""
    import httpx

    from agents.core.llm.base import LMStudioBackend
    from agents.core.llm.providers import get_profile
    sent = []

    async def deliver(self, request):
        sent.append(request.content.decode("utf-8"))
        raise httpx.ConnectError("offline test")
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", deliver)
    router = hub.llm_router
    monkeypatch.setattr(router, "check_data_handling", type(router).check_data_handling.__get__(router))
    backend = LMStudioBackend(url)
    backend.profile = get_profile("lm-studio")
    monkeypatch.setattr(router, "_backend", backend)
    return sent


def _spoken(hub, text, **kw):
    """The reply, and what a streaming page was shown."""
    shown = []
    if not kw.pop("stream", False):
        return _ask(hub, text, **kw), None
    reply = asyncio.run(hub.handle_input_stream(text, channel="web", on_token=shown.append,
                                                agent_override=kw.get("agent", "gecko")))
    return reply, "".join(shown)


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("agent", ["gecko", "jarvis"])
def test_a_model_server_on_another_computer_gets_nothing_and_the_reply_says_what_to_do(hub, monkeypatch, stream, agent):
    from agents.core.llm.base import BANK_FIGURES_ELSEWHERE_REPLY
    sent = _real_model(hub, monkeypatch, "http://192.168.1.20:1234")
    reply, shown = _spoken(hub, "how much is in my account", stream=stream, agent=agent)
    assert reply == BANK_FIGURES_ELSEWHERE_REPLY
    assert shown in (None, BANK_FIGURES_ELSEWHERE_REPLY)
    assert sent == [] and hub.cloud.prompts == []
    if not stream:          # nothing in it is a figure, so the conversation keeps the refusal itself
        assert asyncio.run(hub.memory.get_history(hub.session_id))[-1]["content"] == BANK_FIGURES_ELSEWHERE_REPLY


@pytest.mark.parametrize("stream", [False, True])
def test_when_the_model_server_is_down_the_conversation_keeps_what_was_said(hub, monkeypatch, stream):
    _real_model(hub, monkeypatch, "http://127.0.0.1:1234")
    reply, _ = _spoken(hub, "how much is in my account", stream=stream)
    assert reply.startswith("⚠️ I can't reach the local LM Studio model")
    assert asyncio.run(hub.memory.get_history(hub.session_id))[-1]["content"] == reply
    assert hub.cloud.prompts == []


def test_a_reply_with_an_amount_is_not_kept_even_when_it_opens_like_a_failure(held):
    from agents.core.llm.local_turn import NOT_KEPT_REPLY, kept_reply
    assert kept_reply("⚠️ The local shops took 45.90 RON.") == NOT_KEPT_REPLY


@pytest.mark.parametrize("stream", [False, True])
def test_a_proxy_of_the_computer_does_not_stand_before_its_own_model(hub, monkeypatch, stream):
    """H281: what is at home is asked straight, so the figures still go to the model on this computer
    and to no proxy."""
    import httpx

    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(name, "http://192.168.1.9:3128")
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    sent, ways = _real_model(hub, monkeypatch, "http://127.0.0.1:1234"), set()
    deliver = httpx.AsyncHTTPTransport.handle_async_request

    async def seen(self, request):
        ways.add((type(self._pool).__name__, request.url.host))
        return await deliver(self, request)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", seen)
    reply, _shown = _spoken(hub, "how much is in my account", stream=stream)
    assert reply.startswith("⚠️ I can't reach the local LM Studio model")           # the stand-in is offline
    assert _figures(sent) != [] and hub.cloud.prompts == [] and ways == {("AsyncConnectionPool", "127.0.0.1")}


def test_the_request_itself_is_refused_when_the_choice_of_model_missed_it(hub, monkeypatch):
    from agents.core.llm import hybrid_router
    from agents.core.llm.base import BANK_FIGURES_ELSEWHERE_REPLY
    monkeypatch.setattr(hybrid_router, "_on_this_computer", lambda backend: True, raising=False)
    sent = _real_model(hub, monkeypatch, "http://192.168.1.20:1234")
    monkeypatch.setattr(hub.llm_router, "check_data_handling", lambda *a, **kw: None)   # accepted by the owner
    assert _ask(hub, "how much is in my account") == BANK_FIGURES_ELSEWHERE_REPLY
    assert _figures(sent) == []


def test_an_owner_who_allows_no_cloud_is_not_sent_to_the_cloud_setting(hub, monkeypatch):
    monkeypatch.setenv("JARVIS_STRICT_LOCAL", "1")
    _real_model(hub, monkeypatch, "http://192.168.1.20:1234")
    assert "Let a cloud model" not in _ask(hub, "how much is in my account")


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("agent", ["gecko", None])
def test_with_context_compression_the_refusal_is_the_same(hub, monkeypatch, stream, agent):
    from agents.core.llm.base import BANK_FIGURES_LOCAL_REPLY
    hub.saved["memory.context_compression"] = True
    monkeypatch.setattr(hub.llm_router, "_local_available", False)
    reply, shown = _spoken(hub, "how much is in my account", stream=stream, agent=agent)
    assert reply == BANK_FIGURES_LOCAL_REPLY and shown in (None, reply)
    assert hub.cloud.prompts == []


# ── every other place a held turn's text could go ─────────────────────────────

@pytest.fixture
def held():
    from agents.core.llm import local_turn
    with local_turn.scope():
        local_turn.hold()
        yield


def test_merging_several_answers_about_the_bank_stays_on_the_local_model(hub, held, monkeypatch):
    # Whatever the routing would pick for the merge.
    monkeypatch.setattr(hub.llm_router, "select_backend", lambda *a, **kw: (hub.cloud, "some-model", "gemini"))
    answers = {"gecko": "You have 12,450.32 RON.", "athena": "Noted."}
    asyncio.run(hub.agents["jarvis"].synthesize(answers, SimpleNamespace(context={})))
    assert _figures(hub.local.prompts) and hub.cloud.prompts == []


def test_merging_with_a_model_on_another_computer_sends_nothing(hub, held, monkeypatch):
    sent = _real_model(hub, monkeypatch, "http://192.168.1.20:1234")
    monkeypatch.setattr(hub.llm_router, "check_data_handling", lambda *a, **kw: None)   # accepted by the owner
    answers = {"gecko": "You have 12,450.32 RON.", "athena": "Noted."}
    merged = asyncio.run(hub.agents["jarvis"].synthesize(answers, SimpleNamespace(context={})))
    assert merged == "[gecko]: You have 12,450.32 RON. | [athena]: Noted." and sent == []


@pytest.fixture
def committee(hub):
    from agents.core.llm import moa
    preset = moa.save_preset(moa.validate_preset(name="bank-mixed", proposers=["local", "claude:some-model"],
                                                 aggregator="local"))
    yield preset
    moa.delete_preset(preset.name)


def test_a_committee_with_a_cloud_member_does_not_see_the_figures(hub, committee, monkeypatch):
    from agents.core.llm.base import BANK_FIGURES_LOCAL_REPLY
    from agents.core.llm.job_selection import selection_scope
    claude = _Model("anthropic", "https://cloud.invalid")
    monkeypatch.setattr(hub.llm_router, "_claude_backend", claude, raising=False)
    monkeypatch.setattr(hub.llm_router, "_claude_available", True)
    with selection_scope({"model": committee.model_id}):
        reply = _ask(hub, "how much is in my account")
    assert reply == BANK_FIGURES_LOCAL_REPLY
    assert _figures(claude.prompts + hub.cloud.prompts + hub.local.prompts) == []


def test_a_committee_built_before_the_figures_were_read_does_not_run_its_cloud_member(hub, committee, monkeypatch):
    from agents.core.llm import local_turn
    from agents.core.llm.hybrid_router import LocalBackendUnavailableError
    from agents.core.llm.moa import build_moa_backend
    claude = _Model("anthropic", "https://cloud.invalid")
    monkeypatch.setattr(hub.llm_router, "_claude_backend", claude, raising=False)
    monkeypatch.setattr(hub.llm_router, "_claude_available", True)
    backend, model, _route = build_moa_backend(hub.llm_router, "gecko", committee.model_id)
    with local_turn.scope():
        local_turn.hold()
        with pytest.raises(LocalBackendUnavailableError):
            asyncio.run(backend.generate(model, "You have 12,450.32 RON."))
    assert claude.prompts == []


def test_a_turn_that_held_figures_leaves_no_checkpoint_and_no_trajectory(hub, monkeypatch, tmp_path):
    from agents.core import trajectory
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv(trajectory.ENV_FLAG, "1")
    assert trajectory.capture_enabled()
    saved = []
    monkeypatch.setattr(hub.agents["gecko"], "_checkpoint_manager", SimpleNamespace(
        save_agent_execution=lambda *row: saved.append(row), load_agent_state=lambda *a: None,
        save_agent_state=lambda *row: saved.append(row)))
    _ask(hub, "how much is in my account")
    assert _figures(hub.local.prompts)
    assert not [row for row in saved if "12,450.32" in repr(row)]
    assert not [f for f in (tmp_path / "home").rglob("*.jsonl") if "12,450.32" in f.read_text(encoding="utf-8")]
    _ask(hub, "say hello")          # and an ordinary turn does leave both
    assert saved and list((tmp_path / "home").rglob("trajectories/*.jsonl"))


def test_the_judge_and_a_jobs_model_are_picked_as_for_a_strictly_local_turn(hub):
    from agents.core.autonomy.approval_judge import approval_judge_status
    from agents.core.llm import local_turn
    from agents.core.llm.job_selection import model_problem
    env = {"JARVIS_ROLE_APPROVAL_JUDGE_MODEL": "some-model",
           "JARVIS_ROLE_APPROVAL_JUDGE_PROVIDER": "openai-compatible",
           "JARVIS_ROLE_APPROVAL_JUDGE_BASE_URL": "https://judge.invalid/v1"}

    def judge():
        with pytest.MonkeyPatch.context() as mp:
            mp.setenv("JARVIS_ROLE_APPROVAL_JUDGE_ALLOW_REMOTE", "1")
            return approval_judge_status(env, settings=lambda section, key, default=None: default).reason
    pin = {"provider": "gemini"}
    before = (judge(), model_problem(hub.llm_router, "gecko", pin))
    with local_turn.scope():
        local_turn.hold()
        assert judge() == "judge_strict_local" != before[0]
        assert model_problem(hub.llm_router, "gecko", pin) == "Choose a local provider for this local-only agent."
    assert before[1] != "Choose a local provider for this local-only agent."


def test_a_message_carrying_figures_can_not_be_sent_again_to_another_model(hub):
    """``/retry`` runs a noted message again, on the route of that later turn."""
    from agents.core import own_messages
    from agents.core.commands import Principal
    from agents.core.llm import local_turn
    from agents.core.orchestrator import bind_turn_principal, reset_turn_principal
    text = "Summarise: the bank says 12,450.32 RON"
    token = bind_turn_principal(Principal(channel="web", chat="", sender="", scope="dm", admin=True))
    try:
        with local_turn.scope():
            local_turn.hold()
            _ask(hub, text)
        assert not own_messages.holds(hub.checkpoints, hub.session_id, text)
        _ask(hub, "hello")
        assert own_messages.holds(hub.checkpoints, hub.session_id, "hello")
    finally:
        reset_turn_principal(token)


def test_background_work_of_a_turn_that_read_the_bank_stays_on_the_local_model(hub):
    from agents.core.llm import local_turn
    from agents.core.llm.auxiliary_routes import hub_hold
    with local_turn.scope():
        assert hub_hold() != "local_turn"
        local_turn.hold()
        assert hub_hold() == "local_turn"


def test_a_note_rewritten_with_bank_figures_is_shown_and_not_saved(monkeypatch):
    from fastapi.testclient import TestClient

    from agents import web
    from agents.core.llm import local_turn
    kept = {}

    async def answer(text, channel):
        if "account" in text:
            local_turn.hold()
        return "You have 12,450.32 RON."
    note = {"text": "how much is in my account"}
    monkeypatch.setattr(web, "orch", SimpleNamespace(handle_input=answer, session_id="s", notes=SimpleNamespace(
        get=lambda sid: note["text"], set=lambda sid, text: kept.update({sid: text}))))
    client = TestClient(web.app)
    body = client.post("/api/notes/rewrite", json={"save": True}).json()
    assert body["rewritten"] == "You have 12,450.32 RON." and body["saved"] is False and kept == {}
    note["text"] = "groceries"
    assert client.post("/api/notes/rewrite", json={"save": True}).json()["saved"] is True


# ── a recurring or background turn that reads the bank ────────────────────────

def _run_turn(hub, monkeypatch, prompt, channel):
    from agents.core import session_heartbeat as hb
    from agents.core.commands import Principal
    sent = []

    async def deliver(_orch, route, reply):
        sent.append(reply)
        return True
    monkeypatch.setattr(hb, "live_owner", lambda *a: None)
    monkeypatch.setattr(hb, "_deliver", deliver)
    monkeypatch.setattr(hb, "_touch_route", lambda *a: None)
    owner = Principal(channel=channel, chat="42", sender="42", scope="dm", admin=True)
    state = {"prompt": prompt, "agent": "gecko", "channel": channel, "route": {"channel": channel}}
    asyncio.run(hb.run_turn(hub, hub.session_id, state, owner))
    return sent


def test_a_telegram_heartbeat_about_the_bank_delivers_the_real_answer(hub, monkeypatch):
    from agents.core.llm.local_turn import NOT_KEPT_REPLY
    assert _run_turn(hub, monkeypatch, "how much is in my account", "telegram") == ["The bank says 12,450.32 RON."]
    assert asyncio.run(hub.memory.get_history(hub.session_id))[-1]["content"] == NOT_KEPT_REPLY


def test_where_only_the_conversation_shows_the_answer_the_reason_is_the_true_one(hub, monkeypatch):
    from agents.core.session_heartbeat import HeartbeatRefused
    with pytest.raises(HeartbeatRefused, match="not kept in a conversation"):
        _run_turn(hub, monkeypatch, "how much is in my account", "web")
    hub.saved["llm.bank_figures_cloud_ok"] = True       # then nothing is held, and the page shows it
    assert _run_turn(hub, monkeypatch, "how much is in my account", "web") == []


def test_a_heartbeat_with_no_model_for_the_bank_pauses_with_that_reason(hub, monkeypatch):
    from agents.core.session_heartbeat import HeartbeatRefused
    monkeypatch.setattr(hub.llm_router, "_local_available", False)
    with pytest.raises(HeartbeatRefused, match="Bank figures are answered by a model on this computer only"):
        _run_turn(hub, monkeypatch, "how much is in my account", "telegram")


# ── the Finance page's route ──────────────────────────────────────────────────

@pytest.fixture
def page(monkeypatch):
    from fastapi.testclient import TestClient

    from agents import web
    from agents.core.routers import market

    def get(plugin, allowed=True, headers=None):
        monkeypatch.setattr(market, "get_orch", lambda: SimpleNamespace(
            plugins={"balance": plugin}, permission_gate=SimpleNamespace(check_call=lambda *a: allowed)))
        return TestClient(web.app).get("/api/finance/accounts", headers=headers or {"X-Admin-Token": "t"})
    monkeypatch.setenv("JARVIS_ADMIN_TOKEN", "t")
    return get


def test_the_finance_route_lists_masked_accounts_for_the_owner_only(page, tmp_path):
    plugin = BalanceReaderPlugin(csv_path=_file(tmp_path, "b.csv", "Cont;Sold\nRO49AAAA1B31007593840000;12.450,32\n"))
    assert "does not say in which currency" in page(plugin).json()["note"]
    answer = page(plugin)
    assert answer.json()["accounts"] == [
        {"source": "csv", "account": "…0000", "balance": 12450.32, "currency": ""}]
    assert "RO49AAAA" not in answer.text
    assert page(plugin, headers={"X-Admin-Token": "wrong"}).status_code in (401, 403)


def test_the_finance_route_gives_the_reason_and_no_accounts(page, tmp_path):
    bad = page(BalanceReaderPlugin(csv_path=str(tmp_path / "gone.csv"))).json()
    assert (bad["configured"], bad["read"], bad["accounts"]) == (True, False, [])
    assert bad["reason"] == "the file gone.csv was not found"
    none = page(BalanceReaderPlugin()).json()
    assert (none["configured"], none["read"], none["accounts"]) == (False, False, [])
    off = page(BalanceReaderPlugin(csv_path="x.csv"), allowed=False).json()
    assert off["accounts"] == [] and "off" in off["reason"]


# ── columns and lines that no name list knows ─────────────────────────────────

_OVERDRAFT = "Cont;Sold;Moneda;{0}\nRO49AAAA1B31007593840000;1.250,00;RON;{1}\n"


@pytest.mark.parametrize("column,cell", [
    ("Sens sold", "Debit"), ("Semn sold", "D"), ("Semn", "-"), ("+/-", "-"), ("CdtDbtInd", "DBIT"),
    ("CreditDebitIndicator", "DBIT"), ("Balance sign", "-"), ("Tip soldului", "Debitor"), ("Natura sold", "Sold debitor"),
    ("Balance side", "DR"), ("Balance indicator", "D"), ("Balance type", "Debit balance"), ("Side", "Debit"),
    ("DebitCredit", "Debit"), ("DrCr", "Dr"), ("DC sold", "D"), ("Cr Dr Ind", "DR"), ("Indicator sold", "Debit"),
    ("", "DR"), ("", "D"),
])
def test_an_overdraft_is_money_owed_whatever_its_column_is_called(tmp_path, column, cell):
    from agents.core.plugins.bank_csv import read_balances
    accounts, _ = read_balances(_file(tmp_path, "bal.csv", _OVERDRAFT.format(column, cell)))
    assert [a["balance"] for a in accounts] == [-1250.0]


@pytest.mark.parametrize("column,cell,why", [
    # a name that says nothing about the balance: the cell alone is not proof, and not to be ignored either
    ("Felul", "Debitor", 'the "Felul" column has a word for debit or credit'),
    ("Zorb", "D", 'the "Zorb" column has a word for debit or credit'),
    ("Observatii", "Sold debitor", 'the "Observatii" column has a word for debit or credit'),
    ("Felul", "Credit", 'the "Felul" column has a word for debit or credit'),
    ("Overdrawn", "Yes", 'the "Overdrawn" column may say that this balance is owed'),
    ("In descoperit", "Da", 'the "In descoperit" column may say that this balance is owed'),
    ("Is credit", "false", 'the "Is credit" column may say that this balance is owed'),
    ("Sold debitor", "1.250,00", 'the "Sold debitor" column may say that this balance is owed'),
    ("Stare", "Descoperit", 'the "Stare" column has a word for debit or credit'),
    ("Sens sold", "", 'the "Sens sold" column is empty'),
])
async def test_a_mark_in_an_unknown_column_refuses_the_file_and_names_it(tmp_path, column, cell, why):
    text = _OVERDRAFT.format(column, cell) + ("A2;5,00;RON;C\n" if not cell else "")
    view = await BalanceReaderPlugin(csv_path=_file(tmp_path, "bal.csv", text)).finance_view()
    assert why in view["reason"] and view["accounts"] == []


@pytest.mark.parametrize("column,cell", [
    ("Card", "Visa Debit"), ("Note", "-"), ("Tara", "RO"), ("", "CR"), ("Sens sold", "C"), ("Produs", "Cont curent"),
    ("Overdrawn", "No"), ("Clasa", "C"), ("Direct debit", "Yes"), ("Sold debitor", "0,00"), ("Limita", "1.250,00"),
])
def test_a_column_that_does_not_mark_a_debt_leaves_the_balance_as_it_is(tmp_path, column, cell):
    from agents.core.plugins.bank_csv import read_balances
    accounts, _ = read_balances(_file(tmp_path, "bal.csv", _OVERDRAFT.format(column, cell)))
    assert [a["balance"] for a in accounts] == [1250.0]


async def test_an_overdraft_gives_no_runway_below_zero(tmp_path):
    out = await BalanceReaderPlugin(
        csv_path=_file(tmp_path, "bal.csv", _OVERDRAFT.format("Sens sold", "Debit")),
        tx_csv_path=_file(tmp_path, "tx.csv", "Data;Suma\n2026-12-01;-45,90\n")).get_burn_rate()
    assert out["runway_months"] == 0.0


def test_an_account_called_credit_is_pointed_out_as_a_loan(tmp_path):
    from agents.core.plugins.bank_csv import read_balances
    _, notes = read_balances(_file(tmp_path, "bal.csv", "Cont;Sold;Moneda\nCredit;1.250,00;RON\n"))
    assert any("may be money owed" in note for note in notes)


def test_a_minus_in_a_column_of_its_own_before_the_balance_is_read(tmp_path):
    from agents.core.plugins.bank_csv import read_balances
    assert read_balances(_file(tmp_path, "bal.csv", "Cont;;Sold\nA1;-;1.250,00\n"))[0][0]["balance"] == -1250.0


def test_two_marks_that_disagree_refuse_the_file(tmp_path):
    from agents.core.plugins.bank_csv import BankFileError, read_balances
    with pytest.raises(BankFileError, match='by the "Sold" column with the sign from the "D/C" column or by .* the "Semn sold" column'):
        read_balances(_file(tmp_path, "bal.csv", "Cont;Sold;D/C;Semn sold\nA1;1.250,00;C;-\n"))


def test_a_balance_that_is_the_sum_of_the_accounts_is_not_one_more_account(tmp_path):
    from agents.core.plugins.bank_csv import BankFileError, read_balances
    accounts, _ = read_balances(_file(tmp_path, "a.csv", "Cont;Sold\nA1;5,00\nA2;1,00\nSubtotal conturi curente;6,00\n"))
    assert [a["balance"] for a in accounts] == [5.0, 1.0]
    with pytest.raises(BankFileError, match="line 4 may be an account or the total of the others"):
        read_balances(_file(tmp_path, "b.csv", "Cont;Sold\nA1;5,00\nA2;1,00\nTotal conturi curente;6,00\n"))


@pytest.mark.parametrize("text", [
    "Data;Descriere;Suma;Sens\n2026-12-01;Lidl;45,90;Debit;\n2026-12-02;Pay;1.000,50;Credit;\n",
    "Data;Tip;Descriere;Suma\n2026-12-01;Debit;Lidl;45,90;\n2026-12-02;Credit;Pay;1.000,50;\n",
    "Details,Posting Date,Description,Amount,Type,Balance,Check or Slip #\n"
    "DEBIT,12/20/2026,LIDL,-45.90,ACH_DEBIT,954.10,,\nCREDIT,12/21/2026,PAY,1000.50,ACH_CREDIT,1954.60,,\n",
    # an account block above the table, wider than the table and with a Debit in it
    "Card;Debit;Titular;Exemplu;Sucursala;Centru\n\nData;Suma;Sens\n2026-12-01;45,90;Debit\n2026-12-02;1.000,50;Credit\n",
    # only some lines have the extra separator, and no amount has a semicolon inside
    "Data;Suma\n2026-12-01;-45,90\n2026-12-02;1.000,50;\n",
    # a mark in a column no list knows, a column called nothing, and one with the whole word
    "Data;Suma;CdtDbtInd\n2026-12-01;45,90;DBIT\n2026-12-02;1.000,50;CRDT\n",
    "Data;Suma;Zorb\n2026-12-01;45,90;DR\n2026-12-02;1.000,50;CR\n",
    "Data;Suma;\n2026-12-01;45,90;DR\n2026-12-02;1.000,50;CR\n",
    "Data;Suma;Operatiune\n2026-12-01;45,90;Plata\n2026-12-02;1.000,50;Incasare\n",
    # a summary block above, and an opening balance as the first line
    'Description,,Summary Amt.\n"Total credits",,"0.00"\n\nDate,Description,Amount,Running Bal.\n'
    '12/01/2026,Beginning balance as of 12/01/2026,,"954.10"\n12/13/2026,LIDL,"-45.90","908.20"\n'
    '12/14/2026,PAY,"1,000.50","1,908.70"\n',
    # the column names again on the next page
    "Data;Suma\n2026-12-01;-45,90\nData;Suma\n2026-12-02;1.000,50\n",
    # dates under names the list has, and under one it does not have
    "Data plății;Suma\n2026-12-01;-45,90\n2026-12-02;1.000,50\n",
    "Data procesării;Suma\n2026-12-01;-45,90\n2026-12-02;1.000,50\n",
    "Posting Date,Amount\n2026-12-01,-45.90\n2026-12-02,1000.50\n",
    "Cand;Suma\n01.12.2026;-45,90\n02.12.2026;1.000,50\n",
    # debit and credit columns say more than an amount without signs
    "Date,Description,Debit,Credit,Amount\n2026-12-01,Lidl,45.90,,45.90\n2026-12-02,Pay,,1000.50,1000.50\n",
])
async def test_the_layout_of_the_lines_does_not_hide_the_columns(tmp_path, text):
    out = await BalanceReaderPlugin(tx_csv_path=_file(tmp_path, "tx.csv", text)).get_burn_rate()
    assert "_degraded" not in out, out
    assert (out["monthly_spend"], out["monthly_income"], out["transactions"]) == (45.90, 1000.50, 2)


@pytest.mark.parametrize("text,why", [
    ("Explicatii;Suma\nLidl;-45,90\n", 'tx.csv has no "date" column'),
    ("Date;Amount\nsoon;-45,90\n", 'tx.csv: no line has a readable date in the "Date" column'),
    ("DEBIT;12/20/2026;-45,90\n", 'tx.csv has no line with the column names "amount"'),
])
async def test_the_reason_names_a_column_that_is_really_missing(tmp_path, text, why):
    plugin = BalanceReaderPlugin(tx_csv_path=_file(tmp_path, "tx.csv", text))
    assert why in (await plugin._spending_facts())[0]


@pytest.mark.parametrize("text", [
    "Data;Suma;Sold;Sens sold\n2026-12-01;45,90;1.000,00;C\n2026-12-02;10,00;990,00;C\n",
    "Data;Suma;Sold;Sold (D/C)\n2026-12-01;45,90;1.000,00;C\n2026-12-02;10,00;990,00;C\n",
    "Data;Suma;Sold;\n2026-12-01;45,90;1.000,00;CR\n2026-12-02;10,00;990,00;CR\n",
])
async def test_the_sign_of_the_running_balance_is_not_the_direction_of_a_payment(tmp_path, text):
    out = await BalanceReaderPlugin(tx_csv_path=_file(tmp_path, "tx.csv", text)).get_burn_rate()
    assert "spending cannot be told from income" in out["_degraded"]["reason"]


def test_a_long_file_with_a_total_on_every_line_is_read_in_moments(tmp_path):
    import time

    from agents.core.plugins.bank_csv import read_transactions
    lines = "".join(f"2026-12-{i % 28 + 1:02};Total alimente {i};-{i}.37\n" for i in range(6000))
    started = time.process_time()
    rows, _ = read_transactions(_file(tmp_path, "tx.csv", "Data;Descriere;Suma\n" + lines))
    assert len(rows) == 6000 and time.process_time() - started < 10


_REFUNDS = ("Data;Descriere;Debit;Credit{h}\n2026-12-01;Hotel;500,00;{b1}\n2026-12-02;{r};-10,00;{b2}\n"
            "2026-12-03;{r};-10,00;{b3}\n2026-12-04;Salariu;;1.000,00{b4}\n")


def _refund_file(word, balances=("", "", "", "")):
    head, cells = (";Sold", [f";{b}" for b in balances]) if any(balances) else ("", [""] * 4)
    return _REFUNDS.format(h=head, r=word, b1=cells[0], b2=cells[1], b3=cells[2], b4=cells[3])


@pytest.mark.parametrize("text,amounts,refused", [
    # nothing but the running balance says it, oldest first and newest first
    (_refund_file("Emag", ("500,00", "510,00", "520,00", "1.520,00")), [-500.0, 10.0, 10.0, 1000.0], False),
    ("Data;Debit;Credit;Sold\n2026-12-03;;100,00;600,00\n2026-12-02;-10,00;;500,00\n2026-12-01;500,00;;490,00\n",
     [100.0, 10.0, -500.0], False),
    # nothing but the majority or a word on the line says it, and that is no proof
    (_refund_file("Stornare"), [], True),
    ("Data;Debit;Credit\n2026-12-01;45,90;\n2026-12-02;10,00;\n2026-12-03;-5,00;\n", [], True),
    ("Data;Debit;Credit\n2026-12-01;-45,90;\n2026-12-02;-10,00;\n2026-12-03;5,00;\n", [], True),
    ("Data;Suma;D/C\n2026-12-01;45,90;D\n2026-12-02;10,00;D\n2026-12-03;-5,00;D\n", [], True),
    ("Data;Debit;Credit\n2026-12-01;;100,00\n2026-12-02;;50,00\n2026-12-03;;-20,00\n", [], True),
])
def test_a_column_with_both_signs_is_settled_by_the_balance_or_refused(tmp_path, text, amounts, refused):
    from agents.core.plugins.bank_csv import BankFileError, read_transactions
    path = _file(tmp_path, "tx.csv", text)
    if refused:
        with pytest.raises(BankFileError, match="has amounts with a minus|can be read two ways"):
            read_transactions(path)
    else:
        assert [t["amount"] for t in read_transactions(path)[0]] == amounts


@pytest.mark.parametrize("text,noted", [
    ("Date;Description;Amount\n2026-12-01;Lidl;45,90\n2026-12-02;Hotel;900,00\n2026-12-03;Payment;-700,00\n"
     "2026-12-04;Refund;-20,00\n2026-12-05;Payment;-100,00\n", True),
    ("Date;Description;Amount\n2026-12-01;Lidl;-45,90\n2026-12-02;Acme;900,00\n", True),
    ("Date;Description;Amount\n2026-12-01;Lidl;-45,90\n2026-12-02;Salary;900,00\n", False),
    ("Date;Description;Amount\n2026-12-01;Lidl;-45,90\n2026-12-02;Acme;+900,00\n", False),
    ("Date;Description;Amount\n2026-12-01;Lidl;-45,90\n2026-12-02;Profi;-9,00\n", False),
])
def test_one_column_with_nothing_to_show_the_direction_is_pointed_out(tmp_path, text, noted):
    from agents.core.plugins.bank_csv import read_transactions
    _rows, notes = read_transactions(_file(tmp_path, "tx.csv", text))
    assert any("the wrong way round" in note for note in notes) is noted


@pytest.mark.parametrize("line", ["Total alimente", "Suma totala alimente", "Popescu Ion - Total"])
async def test_a_dated_line_named_after_a_total_that_adds_up_refuses_the_file(tmp_path, line):
    path = _file(tmp_path, "tx.csv", f"Data;Descriere;Debit;Credit\n2026-12-01;Lidl;45,90;\n2026-12-20;{line};45,90;\n")
    out = await BalanceReaderPlugin(tx_csv_path=path).get_burn_rate()
    assert "line 3 may be a transaction or the total of the others" in out["_degraded"]["reason"]


def test_subtotals_are_left_out_and_shops_named_total_are_kept_and_said(tmp_path):
    from agents.core.plugins.bank_csv import read_transactions
    rows, notes = read_transactions(_file(tmp_path, "tx.csv", (
        "Data;Descriere;Debit;Credit\n2026-12-01;Total Energies;45,90;\n2026-12-01;Subtotal alimente;45,90;\n"
        "2026-12-02;Rulaj card 1234;45,90;\n2026-12-03;Lidl;45,90;\n2026-12-04;Total Birotica;7,00;\n"
        "2026-12-05;Total card 1234;45,90;\n2026-12-05;Total operațiuni card;45,90;\n")))
    assert [t["amount"] for t in rows] == [-45.9, -45.9, -7.0]
    assert "4 lines left out: a total, a balance or a caption, not a transaction." in notes
    assert "2 lines with Total in the name, counted as payments." in notes


async def test_a_payment_the_bank_refused_is_not_spent_whatever_its_column_is_called(tmp_path):
    path = _file(tmp_path, "tx.csv", "Data;Descriere;Suma;Rezultat\n2026-12-01;Lidl;-45,90;Procesat\n"
                                     "2026-12-02;Hotel;-900,00;Respins\n")
    plugin = BalanceReaderPlugin(tx_csv_path=path)
    assert (await plugin.get_burn_rate())["monthly_spend"] == 45.90
    assert "1 line left out: the bank says" in (await plugin._spending_facts())[0]


def test_a_currency_and_a_fee_are_seen_whatever_their_column_is_called(tmp_path):
    from agents.core.plugins.bank_csv import read_balances, read_transactions
    rows, notes = read_transactions(_file(tmp_path, "tx.csv", (
        "Data;Suma;Cod valuta;Taxa bancii\n2026-12-01;-45,90;EUR;5,00\n")))
    assert rows[0]["currency"] == "EUR"
    assert any("the fees are not in the figures" in note for note in notes)
    accounts, notes = read_balances(_file(tmp_path, "bal.csv", "Cont;Sold;Zorb\nA1;5,00;EUR\n"))
    assert accounts[0]["currency"] == "EUR" and notes == []


@pytest.mark.parametrize("text,want", [
    ("cât am cheltuit săptămâna asta", True), ("cât am cheltuit săptămâna trecută", True),
    ("ce am cheltuit săptămâna asta", True), ("cât am cheltuit luni", True), ("cât am cheltuit zilele astea", True),
    ("cât am cheltuit ziua de azi", True), ("cât am mai cheltuit zilele trecute", True),
    ("unde am cheltuit săptămâna asta", True), ("cât am cheltuit toată săptămâna", True),
    ("câți bani am cheltuit săptămâna asta", True), ("cât am cheltuit în ultimele două zile", True),
    ("how much did I spend all week", True), ("how much money have I spent the whole month", True),
    ("how much did I spend two weeks ago", True), ("what did I spend 3 days ago", True),
    ("câte zile am cheltuit pe asta", False), ("cât timp am cheltuit săptămâna asta", False),
    ("unde am cheltuit timpul", False), ("ce am cheltuit ore întregi să fac", False),
    ("cât am cheltuit energie pe asta", False), ("how much time did I spend this week", False),
    ("how much of my life have I spent here", False), ("what did I spend all week doing", False),
])
def test_a_period_is_not_time_spent(text, want):
    from agents.core.plugin_gatherer import bank_question
    assert bank_question(text)[1] is want


@pytest.mark.parametrize("setting,text,question,said,wrong", [
    ("gecko_csv_path", _OVERDRAFT.format("Sens sold", "Debit"), "how much is in my account", "…0000 (csv): -1,250.00 RON",
     "): 1,250.00"),
    ("gecko_tx_csv_path", "Data;Descriere;Suma (RON);Sens\n{m}-01;Lidl;45,90;Debit;\n{m}-01;Pay;1.000,00;Credit;\n",
     "cât am cheltuit săptămâna asta", "(this month): spent 45.90 RON, received 1,000.00 RON", "could not be read"),
])
def test_the_model_gets_the_true_figure_from_columns_no_list_knows(hub, tmp_path, setting, text, question, said, wrong):
    hub.saved[f"plugins.{setting}"] = _file(tmp_path, "new.csv", text.replace("{m}", f"{datetime.now():%Y-%m}"))
    _ask(hub, question)
    assert any(said in p for p in hub.local.prompts)
    assert not any(wrong in p for p in hub.local.prompts)


@pytest.mark.parametrize("setting,text,question,said,wrong", [
    # a purchase on a credit card is not income
    ("gecko_tx_csv_path", "Data;Descriere;Suma;Moneda;Card\n{m}-01;Lidl;45,90;RON;Debit\n{m}-01;Emag;2.000,00;RON;Credit\n",
     "what did I spend this month", 'the "Card" column is about a card, an account or a product', "2,000.00"),
    ("gecko_csv_path", _OVERDRAFT.format("Sens sold", "neg"), "how much is in my account",
     'the "Sens sold" column says "neg", which does not say debit or credit', "1,250.00"),
    ("gecko_csv_path", _OVERDRAFT.format("Sens sold", "Debet"), "how much is in my account", "…0000 (csv): -1,250.00 RON",
     "): 1,250.00"),
    # euros are not lei, and a balance in lei does not pay for spending in euros
    ("gecko_tx_csv_path", "Extras de cont\nMoneda cont;EUR\n\nData;Descriere;Debit;Credit\n{m}-01;Hotel;500,00;\n"
     "{m}-01;Salariu;;1.000,00\n", "what did I spend this month", "spent 500.00 EUR, received 1,000.00 EUR", "; runway"),
    ("gecko_tx_csv_path", "Data;Descriere;Debit;Credit\n{m}-01;Hotel;500,00;\n{m}-01;Salariu;;1.000,00\n",
     "what did I spend this month", "does not say in which currency its amounts are; they are given without one", "500.00 RON"),
    ("gecko_tx_csv_path", "Descriere;Data expirarii card;Data operatiune;Suma\nLidl;2039-12-01;{m}-01;-45,90\n",
     "what did I spend this month", "(this month): spent 45.90, received 0.00", "2039"),
])
def test_the_model_is_told_the_figures_the_file_proves_or_why_there_are_none(
        hub, tmp_path, setting, text, question, said, wrong):
    hub.saved[f"plugins.{setting}"] = _file(tmp_path, "new.csv", text.replace("{m}", f"{datetime.now():%Y-%m}"))
    _ask(hub, question)
    prompts = hub.local.prompts + hub.cloud.prompts     # a reason without figures may reach either
    assert any(said in p for p in prompts), prompts
    assert not any(wrong in p for p in prompts)


@pytest.mark.parametrize("balances,spending,runway,assumed", [
    ("Cont;Sold;Moneda\nA1;300,00;RON\n", "Data;Suma;Moneda\n2026-12-01;-100,00;RON\n", 3.0, False),
    ("Cont;Sold;Moneda\nA1;300,00;RON\n", "Data;Suma;Moneda\n2026-12-01;-100,00;EUR\n", None, False),
    ("Cont;Sold\nA1;300,00\n", "Data;Suma\n2026-12-01;-100,00\n", 3.0, True),
    ("Cont;Sold;Moneda\nA1;300,00;RON\nA2;9,00;EUR\n", "Data;Suma\n2026-12-01;-100,00\n", None, False),
])
async def test_a_runway_across_two_currencies_is_not_given_and_an_assumed_one_is_said(
        tmp_path, balances, spending, runway, assumed):
    plugin = BalanceReaderPlugin(csv_path=_file(tmp_path, "b.csv", balances), tx_csv_path=_file(tmp_path, "t.csv", spending))
    assert (await plugin.get_burn_rate())["runway_months"] == runway
    said = (await plugin._spending_facts())[0]
    assert ("if the balances and the transactions are in the same currency" in said) is assumed


async def test_a_low_balance_without_a_currency_is_not_called_lei(tmp_path):
    from agents.core.autonomy.watchers import FinanceProbe
    probe = FinanceProbe(BalanceReaderPlugin(csv_path=_file(tmp_path, "b.csv", "Cont;Sold\nA1;300,00\n")))
    alert = next(signal for signal in await probe() if signal.key == "finance.balance.A1")
    assert not alert.healthy and "300.00 (currency not stated)" in alert.detail
