# SPDX-License-Identifier: AGPL-3.0-or-later
"""Strict Finnish EUR subset shared by reviewed exports and structured imports."""

import base64
import re
from decimal import ROUND_HALF_UP, Decimal

from lxml import etree
from odoo.addons.isecure_reconciliation.models.connection import money

NS = {
    "a": "urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2",
    "b": "urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2",
}
LIMIT = 2 * 1024 * 1024


def one(node, path):
    (child,) = node.findall(path, NS)
    if not child.text or not child.text.strip():
        raise ValueError
    return child


def value(node, path):
    return one(node, path).text.strip()


def amount(node, path):
    field = one(node, path)
    if field.get("currencyID") != "EUR" or not re.fullmatch(
        r"[0-9]{1,10}(?:\.[0-9]{1,2})?", field.text
    ):
        raise ValueError
    return money(Decimal(field.text))


def address(root, side, bid):
    field = one(root, f"a:Accounting{side}Party/a:Party/b:EndpointID")
    digits = bid.replace("-", "")
    if (
        not re.fullmatch(r"[0-9]{8}", digits)
        or field.get("schemeID") != "0216"
        or not re.fullmatch("0037" + digits + "[0-9]{0,5}", field.text)
    ):
        raise ValueError
    for path in ("a:PartyTaxScheme/b:CompanyID", "a:PartyLegalEntity/b:CompanyID"):
        for identifier in root.findall(f"a:Accounting{side}Party/a:Party/" + path, NS):
            if (identifier.text or "").removeprefix("FI").replace("-", "") != digits:
                raise ValueError
    return "0216:" + field.text


def reference_credit(xml, original):
    """Preserve the original invoice number on a linked Odoo credit note."""
    if not original or not 0 < len(xml) <= LIMIT or b"<!DOCTYPE" in xml:
        raise ValueError
    root = _parse(xml)
    if root.tag != "{urn:oasis:names:specification:ubl:schema:xsd:CreditNote-2}CreditNote":
        raise ValueError
    if root.findall("a:BillingReference", NS):
        if value(root, "a:BillingReference/a:InvoiceDocumentReference/b:ID") != original:
            raise ValueError
        return xml
    ref = etree.Element("{%s}BillingReference" % NS["a"])
    document = etree.SubElement(ref, "{%s}InvoiceDocumentReference" % NS["a"])
    etree.SubElement(document, "{%s}ID" % NS["b"]).text = original
    before = next(
        (
            child
            for child in root
            if child.tag
            in {
                "{%s}%s" % (NS["a"], name)
                for name in (
                    "DespatchDocumentReference",
                    "ReceiptDocumentReference",
                    "ContractDocumentReference",
                    "AdditionalDocumentReference",
                    "AccountingSupplierParty",
                )
            }
        ),
        None,
    )
    if before is None:
        raise ValueError
    before.addprevious(ref)
    return etree.tostring(root, encoding="UTF-8", xml_declaration=True)


def _check_payable(root, gross):
    totals = "a:LegalMonetaryTotal/"
    payable = amount(root, totals + "b:PayableAmount")
    prepaid = (
        amount(root, totals + "b:PrepaidAmount")
        if root.findall(totals + "b:PrepaidAmount", NS)
        else 0
    )
    if root.findall(totals + "b:PayableRoundingAmount", NS) and amount(
        root, totals + "b:PayableRoundingAmount"
    ):
        raise ValueError
    if payable == abs(gross) and not prepaid:
        return
    # Odoo has already reconciled a full reversal against the original invoice.
    # No cash is due, but the gross credit still belongs in the VAT and bill totals.
    if gross >= 0 or payable or prepaid != -gross:
        raise ValueError
    value(root, "a:BillingReference/a:InvoiceDocumentReference/b:ID")


def _parse(xml):
    if not 0 < len(xml) <= LIMIT or b"<!DOCTYPE" in xml:
        raise ValueError
    try:
        root = etree.fromstring(
            xml, parser=etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
        )
    except etree.XMLSyntaxError:
        raise ValueError from None
    if root.getroottree().docinfo.doctype:
        raise ValueError
    return root


def offset_totals(xml, reported_tax):
    """For fully offset credits Stage reports VAT as sum and zero cash as sum_tax."""
    root = _parse(xml)
    total = "a:LegalMonetaryTotal/"
    net = amount(root, total + "b:TaxExclusiveAmount")
    gross = amount(root, total + "b:TaxInclusiveAmount")
    if (
        root.tag != "{urn:oasis:names:specification:ubl:schema:xsd:CreditNote-2}CreditNote"
        or not net
        or gross - net != reported_tax
        or amount(root, total + "b:PayableAmount") != 0
        or amount(root, "a:TaxTotal/b:TaxAmount") != reported_tax
        or value(root, "a:BillingReference/a:InvoiceDocumentReference/b:ID") == value(root, "b:ID")
    ):
        raise ValueError
    _check_payable(root, -gross)
    return -net, -gross


def internal_number(xml, summary):
    full = one(_parse(xml), "b:ID").text
    if (
        len(full) > 128
        or full[:20] != summary
        or full.strip() != full
        or not full.isprintable()
    ):
        raise ValueError
    return full


def document(xml, number, issued, net, gross):
    root = _parse(xml)
    kind = "CreditNote" if net < 0 else "Invoice"
    if (
        root.tag != f"{{urn:oasis:names:specification:ubl:schema:xsd:{kind}-2}}{kind}"
        or value(root, "b:ID") != number
        or value(root, "b:IssueDate") != issued.isoformat()
        or value(root, "b:DocumentCurrencyCode") != "EUR"
        or amount(root, "a:LegalMonetaryTotal/b:TaxExclusiveAmount") != abs(net)
        or amount(root, "a:LegalMonetaryTotal/b:TaxInclusiveAmount") != abs(gross)
        or amount(root, "a:TaxTotal/b:TaxAmount") != abs(gross) - abs(net)
    ):
        raise ValueError
    _check_payable(root, gross)
    return root


def details(root, net):
    """Import net line amounts, never silently infer a tax from the gross total."""
    if root.findall("a:AllowanceCharge", NS):
        raise ValueError
    lines = root.findall("a:CreditNoteLine" if net < 0 else "a:InvoiceLine", NS)
    if not 1 <= len(lines) <= 500:
        raise ValueError
    parts = []
    for line in lines:
        name = value(line, "a:Item/b:Name")
        cents = amount(line, "b:LineExtensionAmount")
        category = "a:Item/a:ClassifiedTaxCategory/"
        rate = value(line, category + "b:Percent")
        if (
            len(name) > 256
            or not cents
            or not re.fullmatch(r"[0-9]{1,2}(?:\.[0-9]{1,4})?", rate)
            or value(line, category + "b:ID") != "S"
            or Decimal(rate) <= 0
            or value(line, category + "a:TaxScheme/b:ID") != "VAT"
        ):
            raise ValueError
        parts.append((name, cents, Decimal(rate)))
    if sum(c for _, c, _ in parts) != abs(net):
        raise ValueError
    bases = {}
    for _, cents, rate in parts:
        bases[rate] = bases.get(rate, 0) + cents
    total_tax = 0
    for subtotal in root.findall("a:TaxTotal/a:TaxSubtotal", NS):
        rate = Decimal(value(subtotal, "a:TaxCategory/b:Percent"))
        taxable = amount(subtotal, "b:TaxableAmount")
        tax = amount(subtotal, "b:TaxAmount")
        if (
            not rate.is_finite()
            or bases.pop(rate, None) != taxable
            or value(subtotal, "a:TaxCategory/b:ID") != "S"
            or value(subtotal, "a:TaxCategory/a:TaxScheme/b:ID") != "VAT"
            or (taxable * rate / 100).quantize(Decimal(1), rounding=ROUND_HALF_UP) != tax
        ):
            raise ValueError
        total_tax += tax
    if bases or total_tax != amount(root, "a:TaxTotal/b:TaxAmount"):
        raise ValueError
    return parts


def pdfs(root):
    """Keep only embedded PDFs. Never follow external references or use supplied paths."""
    for ref in root.findall("a:AdditionalDocumentReference/a:Attachment", NS):
        data = one(ref, "b:EmbeddedDocumentBinaryObject")
        if data.get("mimeCode") != "application/pdf":
            raise ValueError
        raw = base64.b64decode("".join(data.text.split()), validate=True)
        if not raw.startswith(b"%PDF-") or not raw.rstrip().endswith(b"%%EOF"):
            raise ValueError
        yield raw


def embed_pdf(xml, pdf):
    if not pdf.startswith(b"%PDF-") or not pdf.rstrip().endswith(b"%%EOF") or len(pdf) > LIMIT:
        raise ValueError
    root = etree.fromstring(xml, parser=etree.XMLParser(resolve_entities=False, no_network=True))
    ref = etree.Element("{%s}AdditionalDocumentReference" % NS["a"])
    etree.SubElement(ref, "{%s}ID" % NS["b"]).text = "InvoicePDF"
    file = etree.SubElement(ref, "{%s}Attachment" % NS["a"])
    etree.SubElement(
        file,
        "{%s}EmbeddedDocumentBinaryObject" % NS["b"],
        mimeCode="application/pdf",
        filename="invoice.pdf",
    ).text = base64.b64encode(pdf).decode("ascii")
    before = root.find("a:ProjectReference", NS)
    if before is None:
        before = root.find("a:AccountingSupplierParty", NS)
    before.addprevious(ref)
    return etree.tostring(root, encoding="UTF-8", xml_declaration=True)
