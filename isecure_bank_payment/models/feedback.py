# SPDX-License-Identifier: AGPL-3.0-or-later
"""Match reports by original message, batch and transaction, never by amount or time."""

from decimal import Decimal, InvalidOperation

from lxml import etree
from odoo.addons.isecure_bank_statement.models.camt import MAX_BYTES, Hold, require

from .sepa import PAIN, PREFIX, STATUS, V3

PAIRS = {PREFIX + STATUS: PAIN, PREFIX + "pain.002.001.03": V3}


def _ns(node):
    return {"": etree.QName(node).namespace}


def _text(root, path, required=True):
    nodes = root.findall(path, _ns(root))
    if not nodes and not required:
        return None
    require(
        len(nodes) == 1 and len(nodes[0]) == 0 and nodes[0].text and nodes[0].text.strip(),
        "Ambiguous payment report. Check the original with the bank.",
    )
    return nodes[0].text.strip()


def parse(data):
    require(0 < len(data) <= MAX_BYTES, "Empty or oversized payment report.")
    try:
        root = etree.fromstring(
            data,
            etree.XMLParser(
                resolve_entities=False, no_network=True, remove_comments=True, remove_pis=True
            ),
        )
    except etree.XMLSyntaxError:
        raise Hold("Unreadable bank feedback. Check the original report.") from None
    status_ns = _ns(root)
    require(
        not root.getroottree().docinfo.doctype
        and status_ns[""] in PAIRS
        and root.tag == "{%s}Document" % status_ns[""]
        and len(root) == 1
        and root[0].tag == "{%s}CstmrPmtStsRpt" % status_ns[""]
        and all(n.tag.startswith("{%s}" % status_ns[""]) for n in root.iter()),
        "Expected one pain.002.001.10 or pain.002.001.03 report.",
    )
    report = root[0]
    groups = report.findall("OrgnlGrpInfAndSts", status_ns)
    require(
        len(groups) == 1 and _text(groups[0], "OrgnlMsgNmId") == PAIRS[status_ns[""]],
        "Check the original payment message type.",
    )
    return _text(groups[0], "OrgnlMsgId"), report


def _check_amount(value, expected):
    if value is not None:
        try:
            require(
                Decimal(value) == Decimal(expected),
                "The reported amount differs from the original.",
            )
        except InvalidOperation:
            raise Hold("Invalid amount in payment report.") from None


def _check_totals(node, original):
    payment_ns = _ns(original)
    count = _text(node, "OrgnlNbOfTxs", False)
    require(
        not count or count == original.findtext("NbOfTxs", namespaces=payment_ns),
        "The transaction count differs from the original.",
    )
    _check_amount(
        _text(node, "OrgnlCtrlSum", False), original.findtext("CtrlSum", namespaces=payment_ns)
    )


def evaluate(report, payload):
    original = etree.fromstring(payload, etree.XMLParser(resolve_entities=False, no_network=True))
    payment_ns = _ns(original)
    status_ns = _ns(report)
    pain = PAIRS.get(status_ns[""])
    require(
        pain
        and not original.getroottree().docinfo.doctype
        and original.tag == "{%s}Document" % (PREFIX + pain),
        "The report format does not match the stored payment.",
    )
    date_path = "ReqdExctnDt" if pain == V3 else "ReqdExctnDt/Dt"
    init = original.find("CstmrCdtTrfInitn", payment_ns)
    batches = {
        b.findtext("PmtInfId", namespaces=payment_ns): b for b in init.findall("PmtInf", payment_ns)
    }
    group = report.find("OrgnlGrpInfAndSts", status_ns)
    require(
        _text(group, "OrgnlMsgId") == init.findtext("GrpHdr/MsgId", namespaces=payment_ns),
        "The report identifies a different payment.",
    )
    _check_totals(group, init.find("GrpHdr", payment_ns))
    group_code = _text(group, "GrpSts", False)
    codes = {group_code} if group_code else set()
    seen = set()
    # Group acceptance alone never proves execution. More specific statuses
    # cover exactly the transactions they reference. Keep uncovered ones open.
    outcomes = set()
    for block in report.findall("OrgnlPmtInfAndSts", status_ns):
        batch = _text(block, "OrgnlPmtInfId")
        require(
            batch in batches and batch not in seen, "Bank feedback references an unexpected batch."
        )
        seen.add(batch)
        source = batches[batch]
        _check_totals(block, source)
        transactions = {
            tx.findtext("PmtId/EndToEndId", namespaces=payment_ns): tx
            for tx in source.findall("CdtTrfTxInf", payment_ns)
        }
        status = _text(block, "PmtInfSts", False)
        if status:
            codes.add(status)
        for tx in block.findall("TxInfAndSts", status_ns):
            key = _text(tx, "OrgnlEndToEndId")
            instr = _text(tx, "OrgnlInstrId", False)
            payment = transactions.pop(key, None)
            # Some reports echo EndToEndId when the order omitted InstrId.
            # An explicit instruction ID always takes precedence.
            require(
                payment is not None
                and (not instr or instr == payment.findtext("PmtId/InstrId", key, payment_ns)),
                "Bank feedback references an unexpected payment.",
            )
            path = "OrgnlTxRef/Amt/InstdAmt"
            amount = _text(tx, path, False)
            if amount:
                require(tx.find(path, status_ns).get("Ccy") == "EUR", "Incorrect report currency.")
                _check_amount(amount, payment.findtext("Amt/InstdAmt", namespaces=payment_ns))
            for field in ("CdtrAcct/Id/IBAN", "DbtrAcct/Id/IBAN", date_path):
                reported = _text(tx, "OrgnlTxRef/" + field, False)
                obj = payment if field.startswith("Cdtr") else source
                require(
                    not reported or reported == obj.findtext(field, namespaces=payment_ns),
                    "Account or execution date differs from the original.",
                )
            value = _text(tx, "TxSts")
            codes.add(value)
            outcomes.add(value)
        if transactions:
            outcomes.add(status or group_code)
    if seen != set(batches):
        outcomes.add(group_code)
    reasons = {n.text for n in report.findall(".//StsRsnInf/Rsn/Cd", status_ns) if n.text}
    detail = ", ".join(sorted(codes)) or "Missing status"
    if reasons:
        detail += " · " + ", ".join(sorted(reasons))
    final = {"ACSC", "ACCC"}
    processing = {"ACTC", "ACCP", "ACSP", "PDNG", "RCVD"}
    if not outcomes or None in outcomes or not codes <= final | processing | {"RJCT"}:
        return "review", detail
    if "RJCT" in codes:
        return ("rejected" if codes == {"RJCT"} else "review"), detail
    if outcomes <= final and not codes.intersection({"PDNG", "RCVD"}):
        return "completed", detail
    return "pending", detail


def transition(previous, new):
    # Reports may be delivered in reverse order. Never silently undo a final status.
    if previous in ("completed", "rejected"):
        if new == "pending":
            return previous
        return previous if new == previous else "review"
    return "review" if previous == "review" else new
