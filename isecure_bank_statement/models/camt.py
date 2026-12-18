# SPDX-License-Identifier: AGPL-3.0-or-later
"""Validate a narrow CAMT profile before handing a statement to the OCA parser."""

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256

from lxml import etree

from ..banks import CAMT as KIND

NS = "urn:iso:std:iso:20022:tech:xsd:" + KIND
MAX_BYTES = 32 * 1024 * 1024


class Hold(Exception):
    """Fixed diagnostic only. Never include remote text, credentials or XML."""


def require(condition, message="Malformed statement. Check the original with the bank."):
    if not condition:
        raise Hold(message)


def one(node, path):
    matches = node.findall(path, {"": NS})
    require(len(matches) == 1)
    return matches[0]


def text(node, path):
    field = one(node, path)
    require(not len(field) and field.text and field.text.strip())
    return field.text.strip()


def dated(node):
    require(len(node) == 1)
    if node[0].tag == f"{{{NS}}}Dt":
        return date.fromisoformat(text(node, "Dt"))
    return datetime.fromisoformat(text(node, "DtTm")).date()


def signed(node):
    value = text(node, "Amt")
    require(
        re.fullmatch(r"[0-9]{1,13}(?:\.[0-9]{1,2})?", value),
        "Amount is outside the supported EUR precision.",
    )
    require(
        one(node, "Amt").get("Ccy") == "EUR", "Currency mismatch. Use a EUR journal and statement."
    )
    side = text(node, "CdtDbtInd")
    require(side in ("CRDT", "DBIT"))
    return Decimal(value) * (1 if side == "CRDT" else -1)


@dataclass(frozen=True)
class Entry:
    booked: date
    amount: Decimal
    reference: str


@dataclass(frozen=True)
class Statement:
    identifier: str
    closing_date: date
    opening: Decimal
    closing: Decimal
    entries: tuple[Entry, ...]
    node: etree._Element


def inspect(payload, iban, start):
    require(0 < len(payload) <= MAX_BYTES, "Empty or oversized statement. Request a smaller file.")
    try:
        parser = etree.XMLParser(
            resolve_entities=False,
            load_dtd=False,
            no_network=True,
            recover=False,
            remove_comments=True,
            remove_pis=True,
        )
        root = etree.fromstring(payload, parser)
        require(
            not root.getroottree().docinfo.doctype,
            "Unsafe XML declaration. Request plain CAMT XML.",
        )
        require(
            root.tag == f"{{{NS}}}Document", "Unsupported file version. Expected camt.053.001.02."
        )
        require(
            all(n.tag.startswith(f"{{{NS}}}") for n in root.iter()),
            "Mixed CAMT namespaces. Request a single-version statement.",
        )
        report = one(root, "BkToCstmrStmt")
        require(
            len(root) == 1 and len(report) == 2 and report[0].tag == f"{{{NS}}}GrpHdr",
            "Only one statement per file is supported. Request separate statements.",
        )
        stmt = one(report, "Stmt")
        account = one(stmt, "Acct")
        require(
            len(one(account, "Id")) == 1
            and text(account, "Id/IBAN").replace(" ", "").upper() == iban,
            "Account mismatch. Check the journal and authorized account before retrying.",
        )
        if account.find(f"{{{NS}}}Ccy") is not None:
            require(
                text(account, "Ccy") == "EUR", "Account currency mismatch. Only EUR is supported."
            )
        identifier = text(stmt, "Id")
        require(len(identifier) <= 35)
        balances = {}
        for bal in stmt.findall(f"{{{NS}}}Bal"):
            kind = text(bal, "Tp/CdOrPrtry/Cd")
            if kind in ("OPBD", "CLBD"):
                require(kind not in balances)
                balances[kind] = signed(bal)
                if kind == "CLBD":
                    closing_date = dated(one(bal, "Dt"))
        require(
            len(balances) == 2, "Opening or closing booked balance missing. Request OPBD and CLBD."
        )
        require(closing_date >= start, "Statement predates the cutover. Check the previous import.")
        entries = []
        refs = set()
        for row in stmt.findall(f"{{{NS}}}Ntry"):
            require(text(row, "Sts") == "BOOK", "Unbooked entry. Wait for a final statement.")
            require(
                len(row.findall("./NtryDtls/TxDtls", {"": NS})) <= 1,
                "Grouped booking. Review its individual transactions manually.",
            )
            booked = dated(one(row, "BookgDt"))
            require(
                start <= booked <= closing_date,
                "Booking outside the import period. Check cutover and dates.",
            )
            ref = next(
                (
                    text(row, key)
                    for key in ("AcctSvcrRef", "NtryRef")
                    if row.find(f"{{{NS}}}{key}") is not None
                ),
                None,
            )
            require(
                ref
                and ref.upper() not in ("NOTPROVIDED", "NONREF")
                and len(ref) <= 35
                and ref not in refs,
                "Missing or repeated bank entry reference. Compare the original with the journal.",
            )
            refs.add(ref)
            entries.append(Entry(booked, signed(row), ref))
        require(
            balances["OPBD"] + sum(e.amount for e in entries) == balances["CLBD"],
            "Balances do not match the entries. Request a complete statement.",
        )
        return Statement(
            identifier, closing_date, balances["OPBD"], balances["CLBD"], tuple(entries), stmt
        )
    except (etree.XMLSyntaxError, ValueError, OverflowError):
        raise Hold("Invalid XML or date. Request a corrected statement.") from None


def oca_values(parser, statement):
    # The OCA file wizard autodetects journals and discards empty statements.
    # Run its CAMT decoder on the strictly parsed node for this bound journal.
    values = parser.parse_statement(NS, statement.node)
    values.pop("account_number", None)
    values.pop("currency", None)
    lines = values["transactions"]
    require(
        len(lines) == len(statement.entries), "Importer changed the entry count. Review the file."
    )
    for line, entry in zip(lines, statement.entries, strict=True):
        require(
            Decimal(str(line["amount"])) == entry.amount
            and line["date"][:10] == entry.booked.isoformat(),
            "Importer changed a booking date or amount. Review the file.",
        )
        line["date"] = entry.booked
        line["unique_import_id"] = "isecure-" + sha256(entry.reference.encode()).hexdigest()
        if line.get("payment_ref") in (False, None, "/"):
            line["payment_ref"] = entry.reference
    values.update(
        name=statement.identifier,
        date=statement.closing_date,
        balance_start=float(statement.opening),
        balance_end_real=float(statement.closing),
    )
    return values
