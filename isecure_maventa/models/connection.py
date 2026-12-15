# SPDX-License-Identifier: AGPL-3.0-or-later
import re
from datetime import date
from decimal import Decimal
from hashlib import sha256
from uuid import UUID

from odoo import Command, fields, models
from odoo.addons.isecure_bank_statement.models import gateway
from odoo.addons.isecure_bank_statement.models.camt import Hold
from odoo.addons.isecure_reconciliation.models.connection import (
    decode,
    money,
    reference,
)
from odoo.exceptions import UserError

from . import ubl

KIND = "MAVENTA_INVOICE_JSON_V1"


def _business_id(identifier):
    """Peppol metadata can use the Finnish VAT form instead of the registry form."""
    if not isinstance(identifier, str):
        raise ValueError
    if re.fullmatch(r"FI[0-9]{8}", identifier):
        return identifier[2:9] + "-" + identifier[9]
    return identifier


def _offset_candidate(obj):
    return (
        obj.get("source_format") == "PEPPOLBIS30"
        and obj.get("origin") == "INTERNAL"
        and obj.get("date_due") in (None, "")
        and money(obj["sum_tax"]) == 0
        and money(obj["sum"]) > 0
    )


def bill(raw, xml=None):
    obj = decode(raw)
    key = str(UUID(obj["id"]))
    number = obj["number"]
    issued = date.fromisoformat(obj["date"])
    net, gross = money(obj["sum"]), money(obj["sum_tax"])
    if xml is not None and _offset_candidate(obj):
        net, gross = ubl.offset_totals(xml, net)
    if net >= 0 and not isinstance(obj.get("date_due"), str):
        raise ValueError
    due = (
        issued
        if net < 0 and obj.get("date_due") in (None, "")
        else date.fromisoformat(obj["date_due"])
    )
    ref = reference(obj.get("reference"))
    if (
        obj["currency"] != "EUR"
        or obj["status"] != "DELIVERED"
        or due < issued
        or not isinstance(number, str)
        or not number.strip()
        or len(number) > 128
        or (not ref and (net >= 0 or obj.get("reference") not in (None, "")))
        or net * gross <= 0
        or abs(gross) < abs(net)
        or obj["sender"]["country"] != "FI"
        or obj["recipient"]["country"] != "FI"
        or key != obj["id"]
    ):
        raise ValueError
    # Internal Maventa summaries project long UBL IDs to 20 characters.
    # The same provider UUID selects both files. Use the full ID for duplicate
    # detection and the draft, with the usual UBL and counterparty checks below.
    if (
        xml is not None
        and len(number) == 20
        and obj.get("origin") == "INTERNAL"
        and obj.get("source_format") == "PEPPOLBIS30"
    ):
        number = ubl.internal_number(xml, number)
    return (
        key,
        number,
        issued,
        due,
        net,
        gross,
        ref,
        _business_id(obj["sender"]["bid"]),
        _business_id(obj["recipient"]["bid"]),
    )


def valid_tax(tax):
    return (
        tax.active
        and tax.type_tax_use == "purchase"
        and tax.amount_type == "percent"
        and tax.amount >= 0
        and not tax.price_include
    )


class Allocation(models.Model):
    _name = "isecure.maventa.allocation"
    _description = "Reviewed Maventa invoice allocation"
    _check_company_auto = True
    _rec_name = "number"
    _positive = models.Constraint(
        "CHECK (net > 0)", "Enter a positive net amount, even for credits."
    )

    source_id = fields.Many2one(
        "isecure.maventa.source", required=True, ondelete="cascade", index=True, check_company=True
    )
    company_id = fields.Many2one(related="source_id.company_id", store=True, index=True)
    supplier_bid = fields.Char(required=True, string="Supplier Business ID")
    number = fields.Char(required=True, string="Document number", size=128)
    credit = fields.Boolean(string="Credit note")
    net = fields.Float(required=True, digits=(16, 2), string="Net EUR")
    expense_id = fields.Many2one(
        "account.account",
        required=True,
        check_company=True,
        domain=[("account_type", "=", "expense")],
    )
    tax_id = fields.Many2one(
        "account.tax", required=True, check_company=True, domain=[("type_tax_use", "=", "purchase")]
    )


class Maventa(models.Model):
    _name = "isecure.maventa.source"
    _inherit = "isecure.provider.source"
    _check_company_auto = True
    _description = "Maventa supplier bills"
    _provider = "maventa"
    _one_connection = models.Constraint(
        "UNIQUE(connection_id)", "Use one Maventa source per journal."
    )

    structured = fields.Boolean(string="Import Peppol lines and embedded PDFs")
    purchase_tax_ids = fields.Many2many(
        "account.tax",
        check_company=True,
        string="Allowed purchase taxes",
        domain=[("type_tax_use", "=", "purchase")],
    )
    allow_sending = fields.Boolean(string="Allow reviewed sales invoices and credit notes")
    sender_uuid = fields.Char(string="Maventa company UUID", copy=False)
    include_pdf = fields.Boolean(string="Embed Odoo invoice PDF")
    allocation_ids = fields.One2many("isecure.maventa.allocation", "source_id")
    buyer_bid = fields.Char(required=True, string="Recipient Business ID")
    journal_id = fields.Many2one(
        "account.journal",
        required=True,
        check_company=True,
        domain=[("type", "=", "purchase")],
    )
    expense_id = fields.Many2one(
        "account.account",
        required=True,
        check_company=True,
        domain=[("account_type", "=", "expense")],
    )
    tax_id = fields.Many2one(
        "account.tax",
        required=True,
        check_company=True,
        domain=[("type_tax_use", "=", "purchase")],
    )

    def action_fetch(self):
        self._begin()
        return self.with_context({}, allowed_company_ids=[self.company_id.id])._fetch()

    def _documents(self):
        if not self.structured:
            for _, raw in self._downloads([KIND]):
                yield raw, None
            return
        self._check_structured()
        try:
            with gateway.session(self.connection_id, provider="maventa") as client:
                refs = gateway.references(client, KIND)
                if len(refs) > 1000:
                    raise ValueError
                total = 0
                for ref in refs:
                    raw = client.download_file_bytes(KIND, ref)
                    total += len(raw)
                    if total > 32 * 1024 * 1024:
                        raise ValueError
                    xml = self._details(client, ref, raw)
                    if xml is None:
                        continue
                    total += len(xml)
                    if total > 32 * 1024 * 1024:
                        raise ValueError
                    yield raw, xml
        except Hold as exc:
            raise UserError(str(exc)) from None

    def _check_structured(self):
        if self.buyer_bid != self.company_id.company_registry:
            raise UserError(self.env._("The recipient Business ID must match your active company."))
        if self.connection_id.bank != "maventa":
            raise UserError(self.env._("Use a dedicated Maventa connection for XML details."))

    def _details(self, client, ref, raw):
        try:
            obj = decode(raw)
            if _offset_candidate(obj):
                # Defer amount checks until the original CreditNote is available.
                identity = str(UUID(obj["id"]))
                issued = date.fromisoformat(obj["date"])
            else:
                identity, _, issued, *_ = bill(raw)
        except (
            KeyError,
            ValueError,
            TypeError,
            AttributeError,
            ArithmeticError,
            OverflowError,
            RecursionError,
        ):
            raise UserError(
                self.env._("Check invoice identity, currency, dates and amounts.")
            ) from None
        if issued < self.connection_id.start_date or self._seen(identity, sha256(raw).hexdigest()):
            return None
        return client.download_file_bytes("MAVENTA_PEPPOL_BIS30", ref)

    def _check_accounts(self):
        tax = self.tax_id
        if (
            self.journal_id.type != "purchase"
            or self.expense_id.account_type != "expense"
            or not valid_tax(tax)
        ):
            raise UserError(
                self.env._(
                    "Choose a purchase journal, expense account and tax-exclusive percentage purchase tax."
                )
            )

    def _fetch(self):
        self._check_accounts()
        for raw, xml in self._documents():
            try:
                self._import_bill(raw, xml)
            except (
                KeyError,
                ValueError,
                AttributeError,
                TypeError,
                OverflowError,
                ArithmeticError,
                RecursionError,
            ):
                raise UserError(
                    self.env._(
                        "Unsupported invoice. Verify recipient, reference, EUR amounts, date and tax before retrying."
                    )
                ) from None
        return self._result()

    def _invoice_lines(self, bid, number, net):
        allocations = self.env["isecure.maventa.allocation"].search(
            [
                ("source_id", "=", self.id),
                ("supplier_bid", "=", bid),
                ("number", "=", number),
            ]
        )
        if any(row.credit != (net < 0) for row in allocations):
            raise UserError(self.env._("Check the credit note sign for document %s.", number))
        parts = [(money(Decimal(str(row.net))), row.expense_id, row.tax_id) for row in allocations]
        if not parts:
            parts = [(abs(net), self.expense_id, self.tax_id)]
        if sum(part[0] for part in parts) != abs(net):
            raise UserError(
                self.env._("Net amounts do not match document %s. Check the VAT split.", number)
            )
        lines = []
        for cents, account, tax in parts:
            if cents <= 0 or account.account_type != "expense" or not valid_tax(tax):
                raise UserError(
                    self.env._("Check purchase taxes and expense accounts for document %s.", number)
                )
            lines.append(
                Command.create(
                    {
                        "name": self.env._("Maventa document %s — review coding", number),
                        "account_id": account.id,
                        "quantity": 1,
                        "price_unit": cents / 100,
                        "tax_ids": [Command.set(tax.ids)],
                    }
                )
            )
        return lines

    def _structured_lines(self, root, net):
        lines = []
        for name, cents, rate in ubl.details(root, net):
            taxes = self.purchase_tax_ids.filtered(
                lambda t, expected=rate: valid_tax(t) and Decimal(str(t.amount)) == expected
            )
            if len(taxes) != 1:
                raise UserError(
                    self.env._("Select exactly one allowed purchase tax for VAT %s%%.", str(rate))
                )
            lines.append(
                Command.create(
                    {
                        "name": name,
                        "account_id": self.expense_id.id,
                        "quantity": 1,
                        "price_unit": cents / 100,
                        "tax_ids": [Command.set(taxes.ids)],
                    }
                )
            )
        return lines

    def _import_bill(self, raw, xml=None):
        key, number, issued, due, net, gross, ref, bid, buyer = bill(raw, xml)
        digest = sha256(raw).hexdigest()
        if not isinstance(bid, str) or not bid.strip() or buyer != self.buyer_bid or bid == buyer:
            raise ValueError
        if issued < self.connection_id.start_date or self._seen(key, digest):
            return
        partner = self.env["res.partner"].search(
            [
                ("company_registry", "=", bid),
                ("parent_id", "=", False),
                ("company_id", "in", [False, self.company_id.id]),
            ],
            limit=2,
        )
        if len(partner) != 1:
            raise UserError(
                self.env._(
                    "Match the supplier to exactly one contact by Company Registry before importing."
                )
            )
        kind = "in_refund" if net < 0 else "in_invoice"
        moves = self.env["account.move"]
        if moves.search_count(
            [
                ("company_id", "=", self.company_id.id),
                ("partner_id", "=", partner.id),
                ("move_type", "=", kind),
                ("ref", "=", number),
                ("state", "!=", "cancel"),
            ],
            limit=1,
        ):
            raise UserError(
                self.env._("A supplier bill with this number already exists. Review it manually.")
            )
        documents = []
        if xml is not None:
            root = ubl.document(xml, number, issued, net, gross)
            ubl.address(root, "Supplier", bid)
            ubl.address(root, "Customer", buyer)
            if net > 0 and (
                ubl.value(root, "b:DueDate") != due.isoformat()
                or reference(ubl.value(root, "a:PaymentMeans/b:PaymentID")) != ref
            ):
                raise ValueError
            lines = self._structured_lines(root, net)
            documents = [("invoice.xml", xml)] + [
                (f"invoice-{i}.pdf", pdf) for i, pdf in enumerate(ubl.pdfs(root), 1)
            ]
            if len(documents) > 11:
                raise ValueError
        else:
            lines = self._invoice_lines(bid, number, net)
        move = moves.create(
            {
                "journal_id": self.journal_id.id,
                "move_type": kind,
                "partner_id": partner.id,
                "date": issued,
                "invoice_date": issued,
                "invoice_payment_term_id": False,
                "invoice_date_due": due,
                "ref": number,
                "payment_reference": ref if net > 0 else False,
                "currency_id": self.company_id.currency_id.id,
                "invoice_line_ids": lines,
            }
        )
        if (
            move.currency_id.name != "EUR"
            or round(move.amount_untaxed * 100) != abs(net)
            or round(move.amount_total * 100) != abs(gross)
            or move.invoice_date_due != due
            or move.state != "draft"
        ):
            raise UserError(
                self.env._(
                    "Draft does not match document %s. Enter the VAT split from the original and check the due date.",
                    number,
                )
            )
        for filename, data in documents:
            self.env["ir.attachment"].create(
                {"name": filename, "raw": data, "res_model": "account.move", "res_id": move.id}
            )
        self._remember(
            identity=key,
            digest=digest,
            date=issued,
            payment_ref=ref if net > 0 else False,
            amount=-gross / 100,
            move_id=move.id,
            partner_id=partner.id,
            account_id=partner.property_account_payable_id.id,
            summary=number,
        )
        return move


class Connection(models.Model):
    _inherit = "isecure.bank.connection"

    def _automatic_providers(self):
        providers = super()._automatic_providers()
        if self.env["isecure.maventa.source"].search_count(
            [
                ("connection_id", "=", self.id),
                ("enabled", "=", True),
                ("auto_match", "=", True),
            ]
        ):
            providers.add("maventa")
        return providers
