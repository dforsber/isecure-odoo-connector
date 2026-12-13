# SPDX-License-Identifier: AGPL-3.0-or-later
"""Only OCA-generated documents enter the payment queue."""

import os
import re
from datetime import date
from decimal import Decimal
from hashlib import sha256

from lxml import etree
from odoo import tools
from odoo.addons.isecure_bank_statement.models.camt import MAX_BYTES, Hold, require
from stdnum import iban

PAIN = "pain.001.001.09"
STATUS = "pain.002.001.10"
PREFIX = "urn:iso:std:iso:20022:tech:xsd:"
P = {"": PREFIX + PAIN}
S = {"": PREFIX + STATUS}


def route(bank, profile):
    if bank == "simulator":
        return {"upload": PAIN, "feedback": STATUS}
    require(
        bank in ("osuuspankki", "nordea")
        and os.getenv("ISECURE_ENABLE_PAYMENT_UPLOADS") == "yes"
        and os.getenv("ISECURE_ENABLE_PRODUCTION") == "yes",
        "Live payments are disabled. Ask the administrator to verify the bank agreement.",
    )
    config = profile.get("payments")
    require(
        isinstance(config, dict)
        and all(
            isinstance(config.get(k), str)
            and 0 < len(config[k]) <= 64
            and config[k].strip() == config[k]
            and config[k].isprintable()
            for k in ("upload", "feedback", "agreement")
        ),
        "Configure the bank file types and agreement on the server.",
    )
    if bank == "nordea":
        customer = config.get("customer")
        require(
            re.fullmatch(r"[0-9]{8,18}", config["agreement"])
            and isinstance(customer, str)
            and 0 < len(customer.strip()) <= 35
            and (not customer.isdigit() or len(customer) <= 13),
            "Check the Nordea BANK agreement and CUST identifier.",
        )
    else:
        require(9 <= len(config["agreement"]) <= 11, "Check the OP BANK agreement identifier.")
    return config


def _identifier(party, code, value):
    require(party.find("Id", P) is None, "Conflicting debtor identifier. Review the agreement.")
    node = etree.Element(etree.QName(P[""], "Id"))
    party.insert(sum(etree.QName(c).localname in ("Nm", "PstlAdr") for c in party), node)
    other = etree.SubElement(etree.SubElement(node, "{%s}OrgId" % P[""]), "{%s}Othr" % P[""])
    etree.SubElement(other, "{%s}Id" % P[""]).text = value
    etree.SubElement(etree.SubElement(other, "{%s}SchmeNm" % P[""]), "{%s}Cd" % P[""]).text = code


def render(order, conn, config, message, created, today):
    require(
        order.payment_type == "outbound"
        and order.payment_method_id.code == "sepa_credit_transfer"
        and order.payment_method_id.pain_version == PAIN
        and order.sepa,
        "Select SEPA Credit Transfer with pain.001.001.09 before preparing payments.",
    )
    require(
        order.company_id == conn.company_id
        and order.journal_id == conn.journal_id
        and order.payment_ids,
        "Check the payment journal, company and confirmed payments.",
    )
    for pay in order.payment_ids:
        require(
            pay.state == "draft"
            and pay.company_id == conn.company_id
            and pay.journal_id == conn.journal_id
            and pay.payment_type == "outbound"
            and pay.currency_id.name == "EUR"
            and pay.partner_bank_id.allow_out_payment
            and pay.amount > 0,
            "Each payment needs a trusted beneficiary account and a positive EUR amount in this journal.",
        )
    raw, _ = order.generate_payment_file()
    require(raw and len(raw) <= MAX_BYTES, "The payment order is empty or too large.")
    root = etree.fromstring(raw, etree.XMLParser(resolve_entities=False, no_network=True))
    require(
        root.tag == "{%s}Document" % P[""] and not root.getroottree().docinfo.doctype,
        "Expected a SEPA v9 document.",
    )
    init = root.find("CstmrCdtTrfInitn", P)
    header = init.find("GrpHdr", P)
    header.find("MsgId", P).text = message
    header.find("CreDtTm", P).text = created
    if conn.bank == "nordea":
        party = header.find("InitgPty", P)
        existing = party.find("Id", P)
        if existing is not None:
            require(
                existing.findtext("OrgId/Othr/Id", namespaces=P) == config["customer"],
                "Initiating party differs from the Nordea CUST identifier.",
            )
            party.remove(existing)
        _identifier(party, "CUST", config["customer"])
    rows = []
    total = Decimal(0)
    remaining = {str(pay.id): pay for pay in order.payment_ids}
    for number, block in enumerate(init.findall("PmtInf", P), 1):
        block.find("PmtInfId", P).text = message[:28] + "-" + str(number)
        debtor = block.findtext("DbtrAcct/Id/IBAN", namespaces=P)
        require(
            debtor == conn.iban and debtor.startswith("FI") and iban.is_valid(debtor),
            "The debtor must match the Finnish IBAN of the connection.",
        )
        if conn.bank != "simulator":
            bic = block.findtext("DbtrAgt/FinInstnId/BICFI", namespaces=P)
            expected = {"osuuspankki": ("OKOYFIHH", "OKOYFIHHXXX"), "nordea": ("NDEAFIHH",)}
            require(bic in expected[conn.bank], "Check the debtor BIC for this bank.")
            _identifier(block.find("Dbtr", P), "BANK", config["agreement"])
        when = block.findtext("ReqdExctnDt/Dt", namespaces=P)
        require(
            when and date.fromisoformat(when) >= today,
            "The execution date has passed. Prepare a new order.",
        )
        require(
            block.findtext("PmtMtd", namespaces=P) == "TRF"
            and block.findtext("PmtTpInf/SvcLvl/Cd", namespaces=P) == "SEPA"
            and block.findtext("ChrgBr", namespaces=P) == "SLEV",
            "Only ordinary EUR SEPA transfers are supported.",
        )
        subtotal = Decimal(0)
        txs = block.findall("CdtTrfTxInf", P)
        for tx in txs:
            key = tx.findtext("PmtId/EndToEndId", namespaces=P)
            pay = remaining.pop(key, None)
            amt = tx.find("Amt/InstdAmt", P)
            account = tx.findtext("CdtrAcct/Id/IBAN", namespaces=P)
            require(
                pay
                and amt is not None
                and amt.get("Ccy") == "EUR"
                and Decimal(amt.text) == Decimal(str(pay.amount))
                and account == pay.partner_bank_id.sanitized_acc_number
                and iban.is_valid(account)
                and when == pay.payment_line_date.isoformat(),
                "Payment amounts, dates or recipients changed.",
            )
            subtotal += Decimal(amt.text)
            rows.append((when, tx.findtext("Cdtr/Nm", namespaces=P), account, amt.text, key))
        require(
            len(txs) == int(block.findtext("NbOfTxs", namespaces=P))
            and subtotal == Decimal(block.findtext("CtrlSum", namespaces=P)),
            "Payment batch totals differ.",
        )
        total += subtotal
    require(
        not remaining
        and len(rows) == int(header.findtext("NbOfTxs", namespaces=P))
        and total == Decimal(header.findtext("CtrlSum", namespaces=P)),
        "Payment order totals differ.",
    )
    with tools.file_open(order.payment_method_id.get_xsd_file_path(), "rb") as source:
        schema = etree.XMLSchema(etree.parse(source))
    require(
        schema.validate(root), "The final SEPA XML failed schema validation. Check bank settings."
    )
    payload = etree.tostring(root, encoding="UTF-8", xml_declaration=True, pretty_print=True)
    return payload, rows, total


def signatures(value):
    from pgpy import PGPSignature

    require(value and len(value) <= 256 * 1024, "Paste the detached ASCII-armored signatures.")
    blocks = re.findall(r"-----BEGIN PGP SIGNATURE-----.*?-----END PGP SIGNATURE-----", value, re.S)
    require(
        1 <= len(blocks) <= 64
        and "".join("".join(blocks).split()) == "".join(value.split())
        and len(set(blocks)) == len(blocks),
        "Paste distinct detached PGP signatures only.",
    )
    try:
        signers = {PGPSignature.from_blob(block).signer for block in blocks}
    except Exception:
        raise Hold("Invalid PGP signature. Sign the downloaded file without changing it.") from None
    require(len(signers) == len(blocks), "Each signature must come from a different key.")
    return blocks


def digest(payload):
    return sha256(payload).hexdigest()
