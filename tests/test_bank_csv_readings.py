"""A bank export gives the figures its own numbers prove, or says which column it cannot read.

The table holds small files with the exact figures or the exact reason. The property tests take
every readable one, rename a column or replace the words in it, and accept the same figures or a
refusal, never other figures.
"""
import random
import re
from datetime import date, timedelta

import pytest

from agents.core.plugins.bank_csv import BankFileError, read_balances, read_transactions


def _read(tmp_path, reader, text):
    path = tmp_path / "x.csv"
    path.write_bytes(text.encode("utf-8"))
    return reader(str(path))


def _amounts(rows):
    return [(f"{r['date']:%m-%d}" if r["date"] else None, round(r["amount"], 2), r["currency"]) for r in rows]


def _balances(rows):
    return [(r["account"], r["balance"], r["currency"]) for r in rows]


_REVOLUT = "Type,Product,Started Date,Completed Date,Description,Amount,Fee,Currency,State,Balance\n"

#: name: (file, the day, the amount and the currency of each transaction)
READABLE = {
    "signs, Romanian": (
        "Data;Descriere;Suma;Moneda\n2026-12-01;Lidl;-45,90;RON\n2026-12-02;Salariu;1.000,50;RON\n",
        [("12-01", -45.9, "RON"), ("12-02", 1000.5, "RON")]),
    "signs beside a kind of card": (
        "Data;Descriere;Suma;Moneda;Tip card\n2026-12-01;Lidl;-45,90;RON;Debit\n2026-12-02;Sal;1000,00;RON;Debit\n"
        "2026-12-03;Alloc;300,00;RON;Debit\n2026-12-04;R;20,00;RON;Credit\n",
        [("12-01", -45.9, "RON"), ("12-02", 1000.0, "RON"), ("12-03", 300.0, "RON"), ("12-04", 20.0, "RON")]),
    "signs beside a card type, English": (
        "Date,Description,Amount,Card type\n2026-12-01,Lidl,-45.90,Debit\n2026-12-02,Emag,-20.00,Credit\n"
        "2026-12-03,Salary,1000.00,Debit\n2026-12-04,Kaufland,-10.00,Debit\n",
        [("12-01", -45.9, ""), ("12-02", -20.0, ""), ("12-03", 1000.0, ""), ("12-04", -10.0, "")]),
    "only payments, with a minus": (
        "Data;Suma\n2026-12-01;-45,90\n2026-12-02;-10,00\n", [("12-01", -45.9, ""), ("12-02", -10.0, "")]),
    "two columns": (
        "Data;Debit;Credit\n2026-12-01;45,90;\n2026-12-02;;1.000,50\n", [("12-01", -45.9, ""), ("12-02", 1000.5, "")]),
    "two columns with 0,00 in the unused one, and a shop called Total": (
        "Data;Descriere;Debit;Credit\n2026-12-01;Total Energies;45,90;0,00\n2026-12-02;Pay;0,00;1.000,50\n",
        [("12-01", -45.9, ""), ("12-02", 1000.5, "")]),
    "two columns, debits with a minus": (
        "Data;Debit;Credit\n2026-12-01;-45,90;0,00\n2026-12-02;0,00;1.000,50\n", [("12-01", -45.9, ""), ("12-02", 1000.5, "")]),
    "two columns and an empty credit column": (
        "Data;Debit;Credit\n2026-12-01;45,90;\n2026-12-02;10,00;\n", [("12-01", -45.9, ""), ("12-02", -10.0, "")]),
    "two columns and a balance, newest first": (
        "Data;Descriere;Debit;Credit;Sold\n2026-12-03;Emag;20,00;;1.934,60\n2026-12-02;Pay;;1.000,50;1.954,60\n"
        "2026-12-01;Lidl;45,90;;954,10\n", [("12-03", -20.0, ""), ("12-02", 1000.5, ""), ("12-01", -45.9, "")]),
    "a refund in the debit column that the balance settles": (
        "Data;Debit;Credit;Sold\n2026-12-01;500,00;;500,00\n2026-12-02;-10,00;;510,00\n2026-12-03;;100,00;610,00\n",
        [("12-01", -500.0, ""), ("12-02", 10.0, ""), ("12-03", 100.0, "")]),
    "German names nobody listed, settled by the signs": (
        "Buchungstag;Verwendungszweck;Betrag;Währung\n01.12.2026;Lidl;-45,90;EUR\n02.12.2026;Gehalt;1.000,50;EUR\n",
        [("12-01", -45.9, "EUR"), ("12-02", 1000.5, "EUR")]),
    "columns nobody listed, settled by the balance": (
        "Tag;Text;Raus;Rein;Stand\n01.12.2026;Lidl;45,90;;954,10\n02.12.2026;Gehalt;;1.000,50;1.954,60\n"
        "03.12.2026;X;4,60;;1.950,00\n", [("12-01", -45.9, ""), ("12-02", 1000.5, ""), ("12-03", -4.6, "")]),
    "German debit and credit": (
        "Buchungstag;Text;Soll;Haben\n01.12.2026;Lidl;45,90;\n02.12.2026;Gehalt;;1.000,50\n",
        [("12-01", -45.9, ""), ("12-02", 1000.5, "")]),
    "D/C": ("Data;Suma;D/C\n2026-12-01;45,90;D\n2026-12-02;1.000,50;C\n", [("12-01", -45.9, ""), ("12-02", 1000.5, "")]),
    "D/C beside a kind of card and the sign of the balance": (
        "Data;Suma;Sens;Tip card;Sold;Sens sold\n2026-12-01;45,90;Debit;Credit;954,10;C\n2026-12-02;1.000,50;Credit;Debit;1.954,60;C\n"
        "2026-12-03;4,60;Debit;Debit;1.950,00;C\n", [("12-01", -45.9, ""), ("12-02", 1000.5, ""), ("12-03", -4.6, "")]),
    "a type column with debit and credit": (
        "Date,Type,Amount\n12/13/2026,Debit,45.90\n12/14/2026,Credit,\"1,000.50\"\n", [("12-13", -45.9, ""), ("12-14", 1000.5, "")]),
    "total and subtotal lines": (
        "Data;Descriere;Suma\n2026-12-01;Lidl;-45,90\n2026-12-01;Subtotal;-45,90\n2026-12-02;Mega;-4,10\n;Total;-50,00\n",
        [("12-01", -45.9, ""), ("12-02", -4.1, "")]),
    "reverted lines, a fee on top and a pending line with one date": (
        _REVOLUT + "CARD_PAYMENT,Current,2026-11-30,2026-12-02,Lidl,-45.90,0.00,RON,COMPLETED,954.10\n"
        "ATM,Current,2026-12-02,2026-12-02,Cash,-100.00,5.00,RON,COMPLETED,849.10\n"
        "TRANSFER,Current,2026-12-03,,To X,-500.00,0.00,RON,REVERTED,\nTOPUP,Current,2026-12-04,2026-12-04,Top,300.00,0.00,RON,COMPLETED,1149.10\n"
        "CARD_PAYMENT,Current,2026-12-05,,Y,-7.00,0.00,RON,PENDING,\n",
        [("12-02", -45.9, "RON"), ("12-02", -105.0, "RON"), ("12-04", 300.0, "RON"), ("12-05", -7.0, "RON")]),
    "a separator at the end of every line": (
        "Data;Suma;Sens\n2026-12-01;45,90;Debit;\n2026-12-02;1.000,50;Credit;\n", [("12-01", -45.9, ""), ("12-02", 1000.5, "")]),
    "a currency above the header": (
        "Extras de cont\nMoneda cont;EUR\n\nData;Descriere;Debit;Credit\n2026-12-01;Hotel;500,00;\n2026-12-02;Salariu;;1.000,00\n",
        [("12-01", -500.0, "EUR"), ("12-02", 1000.0, "EUR")]),
    "a section for each currency": (
        "Cont RON\nData;Descriere;Suma\n2026-12-01;A;-5,00\n2026-12-02;Z;9,00\n\nCont EUR\nData;Descriere;Suma\n2026-12-01;Hotel;-500,00\n",
        [("12-01", -5.0, "RON"), ("12-02", 9.0, "RON"), ("12-01", -500.0, "EUR")]),
    "a description on several lines, with the amount in euros of a payment in lei": (
        "Cont RO49AAAA1B31007593840000 RON\nData;;Detalii tranzactie;;Debit;Credit\n01 decembrie 2026;;Cumparare POS;;254,50;\n"
        ";;Suma: 50,00 EUR;;;\n;;Terminal: HOTEL;;;\n02 decembrie 2026;;Incasare;;;1.000,00\n;;Ordonator: X;;;\n"
        "03 decembrie 2026;;Cumparare POS;;60,00;\n",
        [("12-01", -254.5, "RON"), ("12-02", 1000.0, "RON"), ("12-03", -60.0, "RON")]),
    "a line that may be a section or the rest of a description leaves the currency open": (
        "Cont RON\nDescriere;Data;Suma\nHotel;2026-12-01;-254,50\nSuma 50,00 EUR;;\nSal;2026-12-02;1.000,00\n",
        [("12-01", -254.5, "RON"), ("12-02", 1000.0, "")]),
    "a rate above the header is not the currency": (
        "Curs BNR EUR\nLimita card;1.000 EUR\nData;Suma\n2026-12-01;-45,90\n", [("12-01", -45.9, "")]),
    "a description in the column of the days is not a section": (
        "Cont RON\nData;Suma;Descriere\n2026-12-01;-254,50;Hotel\nSuma: 50,00 EUR;;\n2026-12-02;1.000,00;Sal\n",
        [("12-01", -254.5, "RON"), ("12-02", 1000.0, "")]),
    "a purchase in euros in the column of the days is not a section": (
        "Cont RON\nData;Suma;Descriere\n2026-12-01;-254,50;Hotel\nDecontare valuta EUR;;\n2026-12-02;1.000,00;Sal\n"
        "50,00 EUR;;\n2026-12-03;1,00;Sal\n", [("12-01", -254.5, "RON"), ("12-02", 1000.0, ""), ("12-03", 1.0, "")]),
    "a section with its account number": (
        "Data;Descriere;Suma\nCont curent RON;;\n2026-12-01;A;-5,00\nExtras cont RO49 AAAA 1B31 0075 9384 0000 EUR;;\n2026-12-02;Z;9,00\n",
        [("12-01", -5.0, "RON"), ("12-02", 9.0, "EUR")]),
    "a fee in euros above the header is not the currency": (
        "Comision transfer extern: 10,00 EUR\nData;Suma\n2026-12-01;-45,90\n", [("12-01", -45.9, "")]),
    "an opening balance in euros above the header is the currency": (
        "Sold initial;1.000,00 EUR\nData;Suma\n2026-12-01;-45,90\n", [("12-01", -45.9, "EUR")]),
    "a section that writes its currency as a word": (
        "Cont RON\nData;Suma;Descriere\n2026-12-01;-254,50;Hotel\nCont in euro;;\n2026-12-02;1.000,00;Sal\n"
        "Cont curent $;;\n2026-12-03;5,00;Sal\nCont UAH;;\n2026-12-04;6,00;Sal\n",
        [("12-01", -254.5, "RON"), ("12-02", 1000.0, "EUR"), ("12-03", 5.0, "USD"), ("12-04", 6.0, "UAH")]),
    "a section with its currency in the column of the amounts": (
        "Cont RON\nData;Suma;Descriere\n2026-12-01;-254,50;Hotel\n;Cont EUR;\n2026-12-02;1.000,00;Sal\n",
        [("12-01", -254.5, "RON"), ("12-02", 1000.0, "")]),
    "a description with a currency as a word leaves the currency open": (
        "Cont RON\nData;Suma;Descriere\n2026-12-01;-254,50;Hotel\nPlata in euro;;\n2026-12-02;1.000,00;Sal\n"
        "50 euro;;\n2026-12-03;1,00;Sal\n", [("12-01", -254.5, "RON"), ("12-02", 1000.0, ""), ("12-03", 1.0, "")]),
    "the currency above the header as a word": (
        "Titular;Alfa Euro\nMoneda;Euro\nData;Suma\n2026-12-01;-45,90\n", [("12-01", -45.9, "EUR")]),
    "a holder with a currency in the name and a fee state none": (
        "Titular;Alfa Euro\nComision;€ 10,00\nTaxa;5 euro\nData;Suma\n2026-12-01;-45,90\n", [("12-01", -45.9, "")]),
    "money that is available beside the currency": (
        "Data;Suma;Disponibil;Moneda\n2026-12-01;-45,90;900,00;RON\n2026-12-02;-10,00;70,00;RON\n",
        [("12-01", -45.9, "RON"), ("12-02", -10.0, "RON")]),
    "an amount in the currency of the account beside it": (
        "Data;Suma;Moneda;Suma in lei\n2026-12-01;-100,00;EUR;-509,00\n2026-12-02;-45,90;RON;-45,90\n",
        [("12-01", -100.0, "EUR"), ("12-02", -45.9, "RON")]),
    "the day a card expires is not the day of the payment": (
        "Descriere;Data expirarii card;Data operatiune;Suma\nLidl;01.12.2029;2026-12-01;-45,90\nX;01.12.2029;2026-12-13;-1,00\n",
        [("12-01", -45.9, ""), ("12-13", -1.0, "")]),
    "the day of settlement is not the day of the payment": (
        "Data tranzactiei;Data decontarii;Suma\n2026-11-30;2026-12-02;-45,90\n2026-12-02;2026-12-03;1.000,50\n",
        [("11-30", -45.9, ""), ("12-02", 1000.5, "")]),
    "an original amount, its currency and a rate": (
        "Data;Suma;Curs;Suma originala;Moneda originala;Moneda\n2026-12-01;-49,70;4,97;-10,00;EUR;RON\n"
        "2026-12-02;497,00;4,97;100,00;EUR;RON\n", [("12-01", -49.7, "RON"), ("12-02", 497.0, "RON")]),
    "an account block above, wider than the table": (
        "Card;Debit;Titular;Exemplu;Sucursala;Centru\n\nData;Suma;Sens\n2026-12-01;45,90;Debit\n2026-12-02;1.000,50;Credit\n",
        [("12-01", -45.9, ""), ("12-02", 1000.5, "")]),
}

_CARDS = "is about a card, an account or a product and not about the direction"

#: file: why it gives no figure
REFUSED = {
    "Data;Descriere;Suma;Moneda;Card\n2026-12-01;Lidl;45,90;RON;Debit\n2026-12-02;Emag;2.000,00;RON;Credit\n":
        'every amount in the "Suma" column is positive, so spending cannot be told from income; the "Card" column ' + _CARDS,
    "Data;Suma;Metoda de plata\n2026-12-01;45,90;Debit\n2026-12-02;2.000,00;Credit\n":
        'the "Metoda de plata" column says debit or credit, but its name does not say whether that is the direction',
    "Data;Suma;Metoda de plata\n2026-12-01;-45,90;Debit\n2026-12-02;2.000,00;Debit\n":
        'can be read two ways, by the signs in the "Suma" column or by the "Suma" column with the direction from the '
        '"Metoda de plata" column',
    "Data;Suma;Sens;Tip\n2026-12-01;45,90;Debit;Credit\n2026-12-02;9,00;Credit;Credit\n":
        'by the "Suma" column with the direction from the "Sens" column or by the "Suma" column with the direction from the "Tip"',
    "Data;Suma;Sens\n2026-12-01;-45,90;Debit\n2026-12-02;9,00;Zorb\n":
        'line 3: the "Sens" column says "Zorb", which does not say debit or credit',
    "Data;Suma;D/C;Sold\n2026-12-01;45,90;D;1.000,00\n2026-12-02;10,00;D;1.010,00\n2026-12-03;5,00;C;1.005,00\n":
        'with the direction from the "D/C" column does not agree with the "Sold" column',
    "Data;Suma;Sold\n2026-12-01;45,90;954,10\n2026-12-02;-10,00;964,10\n2026-12-03;5,00;959,10\n":
        'the signs in the "Suma" column do not agree with the "Sold" column',
    # a bill that grows with each purchase looks like an account that grows with each deposit
    "Data;Suma;Sold\n2026-12-01;45,90;45,90\n2026-12-02;10,00;55,90\n": 'every amount in the "Suma" column is positive',
    "Tag;Text;Raus;Rein\n01.12.2026;Lidl;45,90;\n02.12.2026;Gehalt;;1.000,50\n":
        'the "Raus" column and the "Rein" column hold the payments and the income, but nothing shows which is which',
    "Data;Zorb;Betrag\n2026-12-01;-0,05;-45,90\n2026-12-02;0,10;7,00\n":
        'by the signs in the "Zorb" column or by the signs in the "Betrag" column',
    "Data;Suma;Diferenta\n2026-12-01;45,90;0,05\n2026-12-02;7,00;-0,10\n":
        'it is not certain whether the "Diferenta" column or the "Suma" column holds the amount',
    "Data;Suma;Stare\n2026-12-01;-45,90;Finalizat\n2026-12-02;-9,00;Zorb\n":
        'line 3: the "Stare" column says "Zorb", and it is not known whether that payment went through',
    "Data;Suma;Zorb\n2026-12-01;-45,90;COMPLETED\n2026-12-02;-9,00;REVERTED\n":
        'the "Zorb" column may say that some payments did not go through',
    "Data;Zorb;Suma\n2026-12-01;2025-11-01;-45,90\n2026-12-02;2025-12-02;-9,00\n":
        'the "Data" column and the "Zorb" column give different days for the same payment',
    "Data expirarii;Suma\n2026-12-01;-45,90\n": 'the "Data expirarii" column is another date and not the day of each transaction',
    "Data;Suma\n2026-12-01;-45,90\n02.12.2026;-9,00\n": 'the "Data" column has dates written in more than one way',
    "Data;Suma\n2026-12-01;-45,90\n32 foo;-9,00\n2026-12-03;-9,00\n": 'line 3: the "Data" column does not hold a date',
    "Data;Debit;Credit\n2026-12-01;45,90;\n2026-12-02;-10,00;\n2026-12-03;5,00;\n": 'the "Debit" column has amounts with a minus',
    "Data;Suma;Moneda;Valuta\n2026-12-01;-45,90;RON;EUR\n": 'the "Moneda" column and the "Valuta" column do not name the same currency',
    "Data;Suma (EUR);Moneda\n2026-12-01;-45,90;RON\n":
        'the column name in the "Suma (EUR)" column says EUR and another place says RON',
    "Data;Suma;Sens\n2026-12-01;45,90;Debit\n2026-12-02;9,00;\n": 'the "Sens" column is empty on line 3',
    # 509 lei for a payment of 100 euros are not 509 euros
    "Data;Suma;Suma valuta;Valuta\n2026-12-01;-509,00;-100,00;EUR\n2026-12-02;1.000,00;1.000,00;RON\n":
        'the "Valuta" column may be the currency of the "Suma valuta" column and not of the "Suma" column',
    "Data;Debit;Credit;Suma valuta;Valuta\n2026-12-01;509,00;;100,00;EUR\n2026-12-02;;1.018,00;200,00;EUR\n":
        'may be the currency of the "Suma valuta" column and not of the "Debit" column',
    "Date,Amount,Local amount,Local currency\n2026-12-01,-509.00,-100.00,EUR\n":
        'may be the currency of the "Local amount" column and not of the "Amount" column',
    "Data;Suma;Zorb;Moneda\n2026-12-01;-509,00;-100,00;EUR\n2026-12-02;1.000,00;1.000,00;RON\n":
        'may be the currency of the "Zorb" column and not of the "Suma" column',
    "Data;Suma;Echivalent;Moneda\n2026-12-01;-509,00;-100,00;EUR\n2026-12-02;1.018,00;200,00;EUR\n":
        'may be the currency of the "Echivalent" column and not of the "Suma" column',
    # a closing line under a word that is on no list
    "Datum;Text;Betrag\n01.12.2026;A;-45,90\n02.12.2026;B;-4,10\n03.12.2026;C;-1,00\n31.12.2026;Zwischensumme;-51,00\n":
        "line 5 holds the sum of all the other lines",
}

BALANCES = {
    "signs": ("Cont;Sold;Moneda\nA1;12.450,32;RON\nA2;-5,00;EUR\n", [("A1", 12450.32, "RON"), ("A2", -5.0, "EUR")]),
    "a side for each balance": (
        "Cont;Sold;Moneda;Sens sold\nA1;1.250,00;RON;Debet\nA2;5,00;RON;Credit\n", [("A1", -1250.0, "RON"), ("A2", 5.0, "RON")]),
    "two sides that agree": ("Cont;Sold;D/C;Semn sold\nA1;1.250,00;D;-\nA2;5,00;C;+\n", [("A1", -1250.0, ""), ("A2", 5.0, "")]),
    "the currency in the account's name": (
        "Cont;Sold\nCont curent EUR;100,00\nCont curent RON;50,00\n", [("Cont curent EUR", 100.0, "EUR"), ("Cont curent RON", 50.0, "RON")]),
    "the currency as a word in the account's name": (
        "Moneda: RON\nCont;Sold\nCont euro;5,00\nCont €;6,00\nCont lei;7,00\n",
        [("Cont euro", 5.0, "EUR"), ("Cont €", 6.0, "EUR"), ("Cont lei", 7.0, "RON")]),
    **{f"{column} between the balance and the currency": (
        f"Cont;Sold;{column};Moneda\nA1;100,00;80,00;RON\nA2;50,00;50,00;EUR\n", [("A1", 100.0, "RON"), ("A2", 50.0, "EUR")])
       for column in ("Disponibil", "Available", "Suma blocata", "Descoperit de cont", "Dobanda (%)", "Rata dobanzii")},
    "the currency above the header": ("Extras - EUR\n\nCont;Sold\nA1;100,00\n", [("A1", 100.0, "EUR")]),
    "which balance it is, and a limit": (
        "Cont;Sold;Tip sold;Limita\nA1;5,00;Disponibil;10,00\n", [("A1", 5.0, "")]),
    "two balances that are the same": ("Cont;Sold curent;Sold disponibil\nA1;5,00;5,00\n", [("A1", 5.0, "")]),
    "a sign in a column of its own": ("Cont;;Sold\nA1;-;1.250,00\nA2;+;5,00\n", [("A1", -1250.0, ""), ("A2", 5.0, "")]),
    "an opening balance": ("Cont;Sold initial;Sold final\nA1;5,00;7,00\n", [("A1", 7.0, "")]),
}

BALANCES_REFUSED = {
    **{f"Cont;Sold;{column}\nA1;1.250,00;{cell}\n": f'the "{column}" column says "{cell}", which does not say debit or credit'
       for column in ("Sens sold", "Semn sold", "CdtDbtInd", "Tip sold", "Natura sold", "Sens") for cell in ("neg", "De plata")},
    "Cont;Sold;Zorb\nA1;1.250,00;Debet\n": 'the "Zorb" column has a word for debit or credit',
    "Cont;Sold;Tip card\nA1;1.250,00;Debit\n": 'the "Tip card" column has a word for debit or credit',
    "Cont;Sold;Sens\nA1;1.250,00;RO49AAAA1B31\n": 'the "Sens" column says something else, which does not say debit or credit',
    "Cont;Sold;Sens\nA1;1.250,00;\n": 'the "Sens" column is empty',
    "Cont;Sold curent;Sold disponibil\nA1;5,00;15,00\n":
        'can be read two ways, by the "Sold curent" column or by the "Sold disponibil" column, and they give different amounts',
    "Cont;Sold;D/C;Semn sold\nA1;1.250,00;C;-\n": 'can be read two ways, by the "Sold" column with the sign from the "D/C" column',
    "Cont;Sold;Sold valuta;Valuta\nA1;509,00;100,00;EUR\nA2;5,00;5,00;RON\n":
        'the "Valuta" column may be the currency of the "Sold valuta" column and not of the "Sold" column',
    "Cont;Sold;Echivalent;Valuta\nA1;509,00;100,00;EUR\n":
        'may be the currency of the "Echivalent" column and not of the "Sold" column',
    "Cont;Sold;Disponibil valuta;Moneda\nA1;509,00;100,00;EUR\n":
        'may be the currency of the "Disponibil valuta" column and not of the "Sold" column',
    "Cont;Sold\nA1;5,00\nA2;7,00\nSumme;12,00\n": "line 4 holds the sum of the other accounts",
    "Konto;Saldo\nA1;5,00\n": 'has no line with the column names "account" and "balance"; give its columns these names',
}


@pytest.mark.parametrize("name", READABLE)
def test_a_readable_file_gives_exactly_its_figures(tmp_path, name):
    text, want = READABLE[name]
    rows, notes = _read(tmp_path, read_transactions, text)
    assert _amounts(rows) == want
    assert any("does not say in which currency" in note for note in notes) is any(not code for _, _, code in want)


@pytest.mark.parametrize("text", REFUSED)
def test_a_file_that_proves_no_reading_names_the_column_and_gives_nothing(tmp_path, text):
    with pytest.raises(BankFileError) as refused:
        _read(tmp_path, read_transactions, text)
    assert REFUSED[text] in str(refused.value)


@pytest.mark.parametrize("name", BALANCES)
def test_a_readable_balances_file_gives_exactly_its_figures(tmp_path, name):
    text, want = BALANCES[name]
    assert _balances(_read(tmp_path, read_balances, text)[0]) == want


@pytest.mark.parametrize("text", BALANCES_REFUSED)
def test_a_balance_that_may_be_a_debt_is_never_a_positive_figure(tmp_path, text):
    with pytest.raises(BankFileError) as refused:
        _read(tmp_path, read_balances, text)
    assert BALANCES_REFUSED[text] in str(refused.value)


_WORDS = ("neg", "Schuld", "De plată", "în roșu", "Datorat băncii", "Ich schulde der Bank", "Долг", "N", "da", "(-)", "3 luni restanta")


@pytest.mark.parametrize("column", ["Zorb", "Observatii", "Tip", "Status", "Categorie", "Banca", "Titular", ""])
def test_words_beside_a_balance_that_are_not_understood_are_said_to_be_unread(tmp_path, column):
    """Any of them could be a word for money owed, whatever the column is called."""
    for word in _WORDS:
        for text in (f"Cont;Sold;Moneda;{column}\nA1;1.250,00;RON;{word}\n",
                     f"Cont;Sold;Moneda;{column}\nA1;1.250,00;RON;{word}\nA2;5,00;RON;Cont curent\nA3;6,00;RON;\n"):
            rows, notes = _read(tmp_path, read_balances, text)
            assert rows[0]["balance"] == 1250.0
            unread = f'The "{column}" column is not read.' if column else "The unnamed column 4 is not read."
            assert notes == [f"{unread} If it says that a balance is owed, that balance is not money in the account."], word


def test_a_section_may_have_its_currency_under_the_amounts(tmp_path):
    rows, _ = _read(tmp_path, read_transactions, "Cont RON\nData;Suma\n2026-12-01;-254,50\nCont curent;EUR\n2026-12-02;1,00\n")
    assert [r["currency"] for r in rows] == ["RON", "EUR"]


def test_every_column_that_is_not_read_is_named_once(tmp_path):
    _, notes = _read(tmp_path, read_balances, "Cont;Sold;Titular;Zorb;Banca\nA1;1,00;Ana Exemplu;neg;BT\nA2;2,00;Ana Exemplu;poz;BT\n")
    assert "".join(notes).count('The "Titular" column, the "Zorb" column and the "Banca" column are not read. If one of them says') == 1
    _, notes = _read(tmp_path, read_balances, "Cont;Sold;Moneda;Zorb\nA1;1,00;RON;-\nA2;2,00;RON;\n")
    assert "".join(notes).startswith('The "Zorb" column is not read.')     # a dash beside empty cells may be a minus
    many = ";".join(f"K{n}" for n in range(30))
    _, notes = _read(tmp_path, read_balances, f"Cont;Sold;{many}\nA1;1,00;{';'.join(['neg'] * 30)}\n")
    assert 'the "K3" column and 26 more columns are not read. If one of them says' in "".join(notes)


@pytest.mark.parametrize("text", [
    "Cont;Sold;Moneda;IBAN;Tip;Zorb;Data;Limita\nA1;1,00;RON;RO49 AAAA 1B31 0075 9384 0000;Cont curent;;2026-12-01;500,00\n",
    "Cont;Sold;Moneda;Tip;Nr\nA1;1,00;RON;Economii;-\nA2;2,00;EUR;Disponibil;A-17\n",
    "Cont;Sold;Moneda;Zorb\nA1;-1,00;RON;neg\nA2;0,00;RON;Schuld\n",
])
def test_a_column_that_cannot_make_money_a_debt_gets_no_note(tmp_path, text):
    assert _read(tmp_path, read_balances, text)[1] == []


# ── the same figures or a refusal, never other figures ────────────────────────

#: Words that no list has, no name at all, and names that belong to another kind of column.
_OTHER_NAMES = ("Zorb", "Qwx 7", "", "Tip card", "Metoda de plata", "Card type", "Suma", "Value", "Debit", "Credit", "Soll",
                "Sens", "D/C", "Type", "Details", "Status", "Sold", "Balance", "Fee", "Comision", "Moneda", "Currency",
                "Descriere", "Curs", "Nr", "Sens sold", "Suma originala", "Product", "Value",
                "Value date", "Data decontarii")
#: The last two are not tried on a date column: there they rightly say that it is another day.
_FILES = [(read_transactions, _amounts, name, text) for name, (text, _) in READABLE.items()] + [
    (read_balances, _balances, name, text) for name, (text, _) in BALANCES.items()]


def _same(before, after):
    """The same figures; a currency may no longer be stated, and never become another one."""
    return len(before) == len(after) and all(
        (a[0] or "")[:2] == (b[0] or "")[:2] and a[1] == b[1] and b[2] in (a[2], "") for a, b in zip(before, after, strict=True))


def _check(tmp_path, reader, shown, text, before, what):
    try:
        after = shown(_read(tmp_path, reader, text)[0])
    except BankFileError:
        return 0
    assert _same(before, after), f"{what}: {before} became {after}"
    return 1


def _header(lines):
    return next(i for i, line in enumerate(lines) if re.search(r"^(Data|Date|Buch|Tag|Type|Descriere;|Cont;|Cont,)", line))


def test_renaming_any_one_column_never_gives_other_figures(tmp_path):
    kept = tried = 0
    for reader, shown, name, text in _FILES:
        before = shown(_read(tmp_path, reader, text)[0])
        lines = text.split("\n")
        at = _header(lines)
        separator = ";" if ";" in lines[at] else ","
        titles = lines[at].split(separator)
        for column in range(len(titles)):
            for other in _OTHER_NAMES[:-2] if "Dat" in titles[column] else _OTHER_NAMES:
                renamed = separator.join([*titles[:column], other, *titles[column + 1:]])
                changed = "\n".join(renamed if line == lines[at] else line for line in lines)
                kept += _check(tmp_path, reader, shown, changed, before, f"{name}, {titles[column]!r} named {other!r}")
                tried += 1
    assert tried > 3000 and kept > tried / 3        # and it is not refused every time


def test_words_replaced_by_nonsense_never_give_other_figures(tmp_path):
    words = ("Debit", "Credit", "Debet", "D", "C", "COMPLETED", "REVERTED", "PENDING", "Disponibil", "RON", "EUR", "Lidl")
    for reader, shown, name, text in _FILES:
        before = shown(_read(tmp_path, reader, text)[0])
        lines = text.split("\n")
        at = _header(lines)
        for chosen in ([word] for word in words), [words[:5]], [words]:
            for group in chosen:
                for new in (lambda word: "Blorb", lambda word: "Zq" + word.lower() * 2, lambda word: word if len(word) > 6 else ""):
                    cell = re.compile(r"(?<![^;,])(" + "|".join(group) + r")(?![^;,])")
                    body = [cell.sub(lambda m, new=new: new(m[0]), line) for line in lines[at + 1:]]
                    _check(tmp_path, reader, shown, "\n".join([*lines[:at + 1], *body]), before, f"{name}, {group}")


def _written(value):
    text = f"{abs(value):,.2f}".replace(",", " ").replace(".", ",").replace(" ", ".")
    return f"-{text}" if value < 0 else text


def test_a_made_up_ledger_is_read_as_it_was_written_or_refused(tmp_path):
    """The figures behind the file are known, and its columns come in any order and layout."""
    dice = random.Random(20261224)
    read = 0
    for _ in range(700):
        day, balance, lines = date(2026, dice.randint(1, 11), dice.randint(1, 28)), dice.choice([0.0, 50.0, 5000.0]), []
        for _line in range(dice.randint(1, 8)):
            day += timedelta(dice.choice([0, 0, 1, 9]))
            amount = dice.choice([-1, -1, 1]) * dice.choice([10.0, 10.0, 45.9, 1000.0, dice.randint(100, 99999) / 100])
            balance = round(balance + amount, 2)
            lines.append((day, amount, balance))
        blank = dice.choice(["", "0,00", "-"])
        minus = dice.choice([1, -1])
        amounts = [
            [("Suma", [_written(a) for _, a, _ in lines])],
            [("Betrag", [_written(a) for _, a, _ in lines])],
            [("Suma", [_written(abs(a)) for _, a, _ in lines]),
             (dice.choice(["Sens", "Tip", "Zorb"]), [("Debit" if a < 0 else "Credit") for _, a, _ in lines])],
            [(dice.choice(["Debit", "Soll", "Raus"]), [_written(-minus * a) if a < 0 else blank for _, a, _ in lines]),
             (dice.choice(["Credit", "Haben", "Rein"]), [_written(a) if a > 0 else blank for _, a, _ in lines])],
        ]
        columns = [("Data", [f"{d}" for d, _, _ in lines]), *dice.choice(amounts)]
        for extra in (("Sold", [_written(b) for _, _, b in lines]), ("Stand", [_written(b) for _, _, b in lines]),
                      ("Tip card", [dice.choice(["Debit", "Credit"]) for _ in lines]),
                      ("Metoda", [dice.choice(["Debit", "Credit"]) for _ in lines]),
                      ("Ordin", [str(dice.randint(1, 99999)) for _ in lines]),
                      ("Valabil", ["2029-01-01"] * len(lines)), ("Descriere", ["Total Energies"] * len(lines))):
            if dice.random() < 0.3:
                columns.append(extra)
        dice.shuffle(columns)
        order = range(len(lines)) if dice.random() < 0.5 else range(len(lines) - 1, -1, -1)
        text = "\n".join([";".join(title for title, _ in columns), *(";".join(cells[i] for _, cells in columns) for i in order)])
        want = [(f"{lines[i][0]:%m-%d}", round(lines[i][1], 2), "") for i in order]
        try:
            got = _amounts(_read(tmp_path, read_transactions, text)[0])
        except BankFileError:
            continue
        read += 1
        assert got == want, text
    assert read > 250
