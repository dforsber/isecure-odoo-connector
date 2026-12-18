# SPDX-License-Identifier: AGPL-3.0-or-later
"""Verify Processing XML without changing a single signed byte."""

import os
import re
from datetime import date
from decimal import Decimal
from hashlib import sha256

from lxml import etree
from odoo import tools
from odoo.addons.isecure_bank_statement.banks import BANKS, PAYMENT_BANKS, V3, V9
from odoo.addons.isecure_bank_statement.models.camt import Hold, require
from stdnum import iban

PAIN = V9
STATUS = "pain.002.001.10"
PREFIX = "urn:iso:std:iso:20022:tech:xsd:"
P = {"": PREFIX + PAIN}
S = {"": PREFIX + STATUS}


def route(bank, profile):
    if bank == "simulator":
        return {"upload": PAIN, "feedback": STATUS}
    require(
        bank in PAYMENT_BANKS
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
            for k in ("upload", "feedback")
        ),
        "Configure the bank file types on the server.",
    )
    return config


def same_bic(left, right):
    return bool(
        isinstance(left, str)
        and isinstance(right, str)
        and left
        and right
        and left.removesuffix("XXX") == right.removesuffix("XXX")
    )


def verify(raw, conn, body, today, legacy=False):
    require(raw and len(raw) <= 16 * 1024 * 1024, "The payment order is empty or too large.")
    try:
        root = etree.fromstring(raw, etree.XMLParser(resolve_entities=False, no_network=True))
    except etree.XMLSyntaxError:
        raise Hold("Unreadable payment XML.") from None
    require(conn.bank == "simulator" or conn.bank in PAYMENT_BANKS, "Unsupported payment bank.")
    pain = PAIN if conn.bank == "simulator" else BANKS[conn.bank].pain
    ns = {"": PREFIX + pain}
    bic_tag = "BIC" if pain == V3 else "BICFI"
    date_path = "ReqdExctnDt" if pain == V3 else "ReqdExctnDt/Dt"
    with tools.file_open(f"account_banking_sepa_credit_transfer/data/{pain}.xsd", "rb") as source:
        schema = etree.XMLSchema(etree.parse(source))
    require(
        not root.getroottree().docinfo.doctype and schema.validate(root),
        f"Expected a valid {pain} file for the selected bank.",
    )
    init = root.find("CstmrCdtTrfInitn", ns)
    header = init.find("GrpHdr", ns)
    message = header.findtext("MsgId", namespaces=ns)
    created = header.findtext("CreDtTm", namespaces=ns)
    require(re.fullmatch(r"[a-zA-Z0-9._-]{1,35}", message), "Invalid payment message ID.")
    rows = []
    total = Decimal(0)
    remaining = {t["external_id"]: t for t in body["transfers"]}
    batches = set()
    for block in init.findall("PmtInf", ns):
        batch = block.findtext("PmtInfId", namespaces=ns)
        require(batch and batch not in batches, "Duplicate payment batch.")
        batches.add(batch)
        debtor = block.findtext("DbtrAcct/Id/IBAN", namespaces=ns)
        bic = block.findtext("DbtrAgt/FinInstnId/" + bic_tag, namespaces=ns)
        require(
            debtor == conn.iban
            and iban.is_valid(debtor)
            and same_bic(bic, conn.journal_id.bank_account_id.bank_id.bic)
            and (conn.bank == "simulator" or same_bic(bic, BANKS[conn.bank].bic)),
            "The debtor IBAN or BIC differs from the journal.",
        )
        when = block.findtext(date_path, namespaces=ns)
        require(
            when
            and (legacy or when == body["requested_execution_date"])
            and date.fromisoformat(when) >= today,
            "The execution date has passed. Prepare a new order.",
        )
        require(
            block.findtext("PmtMtd", namespaces=ns) == "TRF"
            and block.findtext("PmtTpInf/SvcLvl/Cd", namespaces=ns) == "SEPA"
            and block.findtext("ChrgBr", namespaces=ns) == "SLEV",
            "Only ordinary EUR SEPA transfers are supported.",
        )
        subtotal = Decimal(0)
        txs = block.findall("CdtTrfTxInf", ns)
        for tx in txs:
            key = tx.findtext("PmtId/EndToEndId", namespaces=ns)
            transfer = remaining.pop(key, None)
            amt = tx.find("Amt/InstdAmt", ns)
            account = tx.findtext("CdtrAcct/Id/IBAN", namespaces=ns)
            require(
                transfer
                and (not legacy or transfer["date"] == when)
                and amt is not None
                and amt.get("Ccy") == "EUR"
                and Decimal(amt.text) == Decimal(transfer["money"]["amount"])
                and account == transfer["creditor_account"]["iban"]
                and iban.is_valid(account)
                and (
                    legacy
                    or (
                        tx.findtext("Cdtr/Nm", namespaces=ns) == transfer["creditor"]["name"]
                        and (
                            same_bic(
                                tx.findtext("CdtrAgt/FinInstnId/" + bic_tag, namespaces=ns),
                                transfer["creditor_agent"]["bic"],
                            )
                            if transfer.get("creditor_agent")
                            else tx.find("CdtrAgt", ns) is None
                        )
                    )
                ),
                "Payment amount, currency or beneficiary differs from the order.",
            )
            if not legacy:
                rem = transfer["remittance"]
                free = tx.findall("RmtInf/Ustrd", ns)
                refs = tx.findall("RmtInf/Strd", ns)
                if "reference" in rem:
                    require(
                        not free
                        and len(refs) == 1
                        and refs[0].findtext("CdtrRefInf/Ref", namespaces=ns) == rem["reference"]
                        and refs[0].findtext("CdtrRefInf/Tp/CdOrPrtry/Cd", namespaces=ns) == "SCOR",
                        "The creditor reference differs from the order.",
                    )
                else:
                    require(
                        not refs and [node.text for node in free] == rem["text_lines"],
                        "The payment message differs from the order.",
                    )
            subtotal += Decimal(amt.text)
            rows.append((when, tx.findtext("Cdtr/Nm", namespaces=ns), account, amt.text, key))
        require(
            len(txs) == int(block.findtext("NbOfTxs", "0", ns))
            and subtotal == Decimal(block.findtext("CtrlSum", "-1", ns)),
            "Payment batch totals differ.",
        )
        total += subtotal
    require(
        not remaining
        and len(rows) == int(header.findtext("NbOfTxs", namespaces=ns))
        and total == Decimal(header.findtext("CtrlSum", "-1", ns)),
        "Payment order totals differ.",
    )
    return message, created, rows, total


def signatures(value):
    from pgpy import PGPSignature

    require(
        value and len(value) <= 256 * 1024,
        "Paste the detached ASCII-armored signatures.",
    )
    blocks = re.findall(
        r"-----BEGIN PGP SIGNATURE-----.*?-----END PGP SIGNATURE-----", value, re.DOTALL
    )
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
