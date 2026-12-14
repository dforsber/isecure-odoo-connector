# SPDX-License-Identifier: AGPL-3.0-or-later
from datetime import date
from decimal import Decimal
from hashlib import sha256
from uuid import UUID

from odoo import Command, fields, models
from odoo.addons.isecure_reconciliation.models.connection import (
    decode,
    money,
    reference,
)
from odoo.exceptions import UserError

KIND = "MAVENTA_INVOICE_JSON_V1"


def bill(raw):
    obj = decode(raw)
    key = str(UUID(obj["id"]))
    number = obj["number"]
    issued = date.fromisoformat(obj["date"])
    net, gross = money(obj["sum"]), money(obj["sum_tax"])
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
    return (
        key,
        number,
        issued,
        due,
        net,
        gross,
        ref,
        obj["sender"]["bid"],
        obj["recipient"]["bid"],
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

    def _fetch(self):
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
        for _, raw in self._downloads([KIND]):
            try:
                self._import_bill(raw)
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

    def _import_bill(self, raw):
        key, number, issued, due, net, gross, ref, bid, buyer = bill(raw)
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
                "invoice_line_ids": self._invoice_lines(bid, number, net),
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
