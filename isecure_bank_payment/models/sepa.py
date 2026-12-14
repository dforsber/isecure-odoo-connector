# SPDX-License-Identifier: AGPL-3.0-or-later
"""Verify Processing XML without changing a single signed byte."""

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
            for k in ("upload", "feedback")
        ),
        "Configure the bank file types on the server.",
    )
    return config


def same_bic(left, right):
    return bool(left and right and left.removesuffix("XXX") == right.removesuffix("XXX"))


def verify(raw, conn, body, today, legacy=False):
    require(raw and len(raw) <= MAX_BYTES, "The payment order is empty or too large.")
    try:
        root = etree.fromstring(raw, etree.XMLParser(resolve_entities=False, no_network=True))
    except etree.XMLSyntaxError:
        raise Hold("Unreadable payment XML.") from None
    with tools.file_open(
        "account_banking_sepa_credit_transfer/data/pain.001.001.09.xsd", "rb"
    ) as source:
        schema = etree.XMLSchema(etree.parse(source))
    require(
        not root.getroottree().docinfo.doctype and schema.validate(root),
        "Expected a valid pain.001.001.09 file.",
    )
    init = root.find("CstmrCdtTrfInitn", P)
    header = init.find("GrpHdr", P)
    message = header.findtext("MsgId", namespaces=P)
    created = header.findtext("CreDtTm", namespaces=P)
    require(re.fullmatch(r"[a-zA-Z0-9._-]{1,35}", message), "Invalid payment message ID.")
    rows = []
    total = Decimal(0)
    remaining = {t["external_id"]: t for t in body["transfers"]}
    batches = set()
    for block in init.findall("PmtInf", P):
        batch = block.findtext("PmtInfId", namespaces=P)
        require(batch and batch not in batches, "Duplicate payment batch.")
        batches.add(batch)
        debtor = block.findtext("DbtrAcct/Id/IBAN", namespaces=P)
        bic = block.findtext("DbtrAgt/FinInstnId/BICFI", namespaces=P)
        require(
            debtor == conn.iban
            and iban.is_valid(debtor)
            and same_bic(bic, conn.journal_id.bank_account_id.bank_id.bic),
            "The debtor IBAN or BIC differs from the journal.",
        )
        when = block.findtext("ReqdExctnDt/Dt", namespaces=P)
        require(
            when
            and (legacy or when == body["requested_execution_date"])
            and date.fromisoformat(when) >= today,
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
            transfer = remaining.pop(key, None)
            amt = tx.find("Amt/InstdAmt", P)
            account = tx.findtext("CdtrAcct/Id/IBAN", namespaces=P)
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
                        tx.findtext("Cdtr/Nm", namespaces=P) == transfer["creditor"]["name"]
                        and same_bic(
                            tx.findtext("CdtrAgt/FinInstnId/BICFI", namespaces=P),
                            transfer["creditor_agent"]["bic"],
                        )
                    )
                ),
                "Payment amount, currency or beneficiary differs from the order.",
            )
            if not legacy:
                rem = transfer["remittance"]
                free = tx.findall("RmtInf/Ustrd", P)
                refs = tx.findall("RmtInf/Strd", P)
                if "reference" in rem:
                    require(
                        not free
                        and len(refs) == 1
                        and refs[0].findtext("CdtrRefInf/Ref", namespaces=P) == rem["reference"]
                        and refs[0].findtext("CdtrRefInf/Tp/CdOrPrtry/Cd", namespaces=P) == "SCOR",
                        "The creditor reference differs from the order.",
                    )
                else:
                    require(
                        not refs and [node.text for node in free] == rem["text_lines"],
                        "The payment message differs from the order.",
                    )
            subtotal += Decimal(amt.text)
            rows.append((when, tx.findtext("Cdtr/Nm", namespaces=P), account, amt.text, key))
        require(
            len(txs) == int(block.findtext("NbOfTxs", "0", P))
            and subtotal == Decimal(block.findtext("CtrlSum", "-1", P)),
            "Payment batch totals differ.",
        )
        total += subtotal
    require(
        not remaining
        and len(rows) == int(header.findtext("NbOfTxs", namespaces=P))
        and total == Decimal(header.findtext("CtrlSum", "-1", P)),
        "Payment order totals differ.",
    )
    return message, created, rows, total


def signatures(value):
    from pgpy import PGPSignature

    require(
        value and len(value) <= 256 * 1024,
        "Paste the detached ASCII-armored signatures.",
    )
    blocks = re.findall(r"-----BEGIN PGP SIGNATURE-----.*?-----END PGP SIGNATURE-----", value, re.DOTALL)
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
