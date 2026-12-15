# SPDX-License-Identifier: AGPL-3.0-or-later
from uuid import uuid4

from odoo import Command, fields, models
from odoo.exceptions import UserError
from requests import RequestException

from . import epayment


class Source(models.Model):
    _inherit = "isecure.mobilepay.source"
    links_enabled = fields.Boolean(string="Allow invoice links", copy=False)
    merchant_serial = fields.Char(string="Sales unit number (MSN)", copy=False)
    link_mode = fields.Selection(
        [("test", "Test"), ("live", "Live")], default="test", required=True
    )


class Invoice(models.Model):
    _inherit = "account.move"

    def action_isecure_mobilepay(self):
        self.ensure_one()
        self = self.with_context({}, allowed_company_ids=[self.env.company.id])
        self.check_access("write")
        self.lock_for_update()
        links = self.env["isecure.mobilepay.link"]
        current = links.search([("invoice_id", "=", self.id)], order="id desc", limit=1)
        if not current or current.state in ("expired", "cancelled"):
            sources = self.env["isecure.mobilepay.source"].search(
                [
                    ("company_id", "=", self.env.company.id),
                    ("enabled", "=", True),
                    ("links_enabled", "=", True),
                ]
            )
            if len(sources) != 1 or not sources.merchant_serial:
                raise UserError(
                    self.env._(
                        "Enable one Vipps MobilePay source and enter the sales unit number."
                    )
                )
            sources._begin()
            if sources.connection_id.bank != "mobilepay":
                raise UserError(self.env._("Choose a dedicated MobilePay connection."))
            self._check_link_balance()
            # Apply an earlier cancellation before the partial unique index checks the replacement.
            current.flush_recordset(["state"])
            current = links.sudo().create(
                {
                    "invoice_id": self.id,
                    "source_id": sources.id,
                    "reference": "OD" + uuid4().hex,
                    "mode": sources.link_mode,
                    "msn": sources.merchant_serial,
                    "amount_cents": round(self.amount_residual * 100),
                    "customer_id": self.commercial_partner_id.id,
                    "journal_id": sources.journal_id.id,
                    "receipts_id": sources.receipts_id.id,
                }
            )
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Vipps MobilePay link"),
            "res_model": links._name,
            "res_id": current.id,
            "view_mode": "form",
        }

    def _check_link_balance(self):
        if (
            self.company_id != self.env.company
            or self.state != "posted"
            or self.move_type != "out_invoice"
            or self.currency_id.name != "EUR"
            or self.company_id.currency_id.name != "EUR"
            or not 0 < round(self.amount_residual * 100) <= 2147483647
        ):
            raise UserError(
                self.env._(
                    "Select a posted, outstanding EUR customer invoice in the current company."
                )
            )


class PaymentLink(models.Model):
    _name = "isecure.mobilepay.link"
    _description = "Vipps MobilePay invoice link"
    _rec_name = "invoice_id"
    _check_company_auto = True
    _unique_reference = models.Constraint(
        "UNIQUE(reference)", "Payment reference already in use."
    )
    _one_open = models.UniqueIndex(
        "(invoice_id) WHERE state NOT IN ('expired','cancelled')",
        "This invoice already has a payment link.",
    )
    invoice_id = fields.Many2one(
        "account.move", check_company=True, required=True, ondelete="restrict"
    )
    source_id = fields.Many2one(
        "isecure.mobilepay.source",
        check_company=True,
        required=True,
        ondelete="restrict",
    )
    company_id = fields.Many2one(
        related="invoice_id.company_id", store=True, index=True
    )
    customer_id = fields.Many2one("res.partner", required=True, check_company=True)
    journal_id = fields.Many2one("account.journal", required=True, check_company=True)
    receipts_id = fields.Many2one("account.account", required=True, check_company=True)
    reference = fields.Char(required=True)
    mode = fields.Char(required=True)
    msn = fields.Char(required=True, string="MSN")
    amount_cents = fields.Integer(required=True, string="Amount in EUR cents")
    amount = fields.Float(compute="_amount", digits=(16, 2), string="Amount EUR")
    checkout_url = fields.Char(string="Customer payment link")
    checked_at = fields.Datetime()
    issue = fields.Char()
    booking_id = fields.Many2one(
        "account.move", check_company=True, ondelete="restrict"
    )
    reversal_id = fields.Many2one(
        "account.move", check_company=True, ondelete="restrict"
    )
    state = fields.Selection(
        [
            (x, x.title())
            for x in (
                "draft",
                "unknown",
                "open",
                "authorized",
                "captured",
                "cancelled",
                "expired",
                "refunded",
                "review",
            )
        ],
        required=True,
        default="draft",
    )
    pending = fields.Char()

    def _amount(self):
        for row in self:
            row.amount = row.amount_cents / 100

    def _guard(self, check_balance=False):
        self.ensure_one()
        self.check_access("read")
        self.invoice_id.check_access("write")
        self.invoice_id.lock_for_update()
        self.lock_for_update()
        source = self.source_id
        source._begin()
        if (
            source.connection_id.bank != "mobilepay"
            or not source.links_enabled
            or self.mode != source.link_mode
            or self.msn != source.merchant_serial
            or self.customer_id != self.invoice_id.commercial_partner_id
            or source.receipts_id != self.receipts_id
            or source.journal_id != self.journal_id
            or self.company_id != self.env.company
        ):
            raise UserError(
                self.env._(
                    "Restore the original company, customer and MobilePay settings."
                )
            )
        if check_balance:
            self.invoice_id._check_link_balance()
            if round(self.invoice_id.amount_residual * 100) != self.amount_cents:
                raise UserError(
                    self.env._(
                        "The invoice balance changed. Do not collect this amount."
                    )
                )

    def _run(self, operation):
        self = self.with_context({}, allowed_company_ids=[self.env.company.id])
        self._guard(operation in ("create", "capture"))
        transitions = {
            "create": ("draft",),
            "cancel": ("open", "authorized"),
            "capture": ("authorized",),
            "refund": ("captured",),
        }
        if operation != "check" and (
            self.issue or self.pending or self.state not in transitions[operation]
        ):
            raise UserError(
                self.env._(
                    "Check the existing payment before attempting another action."
                )
            )
        if self.state in ("refunded", "expired", "cancelled") or (
            operation == "check" and self.state == "draft"
        ):
            return False
        try:
            config = epayment.profile(
                self.env.cr.dbname, self.company_id.id, self.msn, self.mode
            )
        except (OSError, ValueError, TypeError):
            raise UserError(
                self.env._(
                    "Check the server-side MobilePay profile and live access switch."
                )
            ) from None
        try:
            state, url = epayment.call(
                config,
                self.mode,
                self.msn,
                self.reference,
                self.amount_cents,
                operation,
            )
        except (ValueError, KeyError, AttributeError, TypeError, RequestException):
            self.sudo().write(
                {
                    "state": "unknown" if self.state == "draft" else self.state,
                    "issue": self.env._(
                        "Unconfirmed response. Check status and the merchant portal before continuing."
                    ),
                    "pending": operation if operation != "check" else self.pending,
                    "checkout_url": False,
                }
            )
            return False
        if (
            self.state == "captured" and state not in ("captured", "refunded", "review")
        ) or (self.state == "authorized" and state in ("open", "expired")):
            state = "review"
        pending = self.pending if operation == "check" else operation
        if pending and state in {
            "create": {"unknown"},
            "capture": {"authorized"},
            "cancel": {"open", "authorized"},
            "refund": {"captured"},
        }.get(pending, set()):
            self.sudo().write(
                {
                    "issue": self.env._(
                        "The change is not confirmed yet. Check again."
                    ),
                    "pending": pending,
                    "checkout_url": False,
                }
            )
            return False
        self.sudo().write(
            {
                "state": state,
                "checkout_url": (url or self.checkout_url)
                if state == "open"
                else False,
                "pending": False,
                "checked_at": fields.Datetime.now(),
                "issue": self.env._("Review the amounts in the merchant portal.")
                if state == "review"
                else False,
            }
        )
        return True

    def action_discard(self):
        self.ensure_one()
        self.check_access("read")
        self.lock_for_update()
        if self.state != "draft" or self.company_id != self.env.company:
            raise UserError(self.env._("Only unsent drafts can be discarded."))
        self.sudo().write({"state": "cancelled"})
        return True

    def action_issue(self):
        return self._run("create")

    def action_check(self):
        return self._run("check")

    def action_cancel(self):
        return self._run("cancel")

    def action_capture(self):
        return self._run("capture")

    def action_refund(self):
        return self._run("refund")

    def action_record(self):
        self = self.with_context({}, allowed_company_ids=[self.env.company.id])
        self._guard()
        if self.state not in ("captured", "refunded") or self.pending or self.issue:
            raise UserError(self.env._("Confirm the final amount first."))
        if self.state == "refunded":
            if self.booking_id and not self.reversal_id:
                booking = self.booking_id
                booking.lock_for_update()
                if (
                    booking.state != "posted"
                    or booking.ref != self.reference
                    or booking.journal_id != self.journal_id
                    or len(booking.line_ids) != 2
                    or not booking.line_ids.filtered(
                        lambda l: (
                            l.account_id == self.receipts_id
                            and l.balance == self.amount
                        )
                    )
                    or not booking.line_ids.filtered(
                        lambda l: (
                            l.account_id.account_type == "asset_receivable"
                            and l.partner_id == self.customer_id
                            and l.balance == -self.amount
                            and self.invoice_id
                            in l.matched_debit_ids.debit_move_id.move_id
                        )
                    )
                ):
                    raise UserError(
                        self.env._(
                            "The original receipt changed. Review it before reversing."
                        )
                    )
                reversal = self.booking_id._reverse_moves(
                    [{"date": fields.Date.context_today(self)}], cancel=True
                )
                self.sudo().write({"reversal_id": reversal.id})
            return True
        if self.booking_id:
            return True
        if not self.action_check() or self.state != "captured":
            return False
        self._guard(True)
        invoice = self.invoice_id
        lines = invoice.line_ids.filtered(
            lambda l: (
                l.account_id.account_type == "asset_receivable" and not l.reconciled
            )
        )
        lines.lock_for_update()
        if (
            len(lines.account_id) != 1
            or self.receipts_id == self.source_id.clearing_id
            or self.receipts_id.account_type != "asset_current"
            or self.journal_id.type != "general"
            or round(sum(lines.mapped("amount_residual")) * 100) != self.amount_cents
        ):
            raise UserError(
                self.env._("Review the open receivable and clearing account.")
            )
        amount = self.amount
        move = self.env["account.move"].create(
            {
                "journal_id": self.journal_id.id,
                "date": fields.Date.context_today(self),
                "ref": self.reference,
                "line_ids": [
                    Command.create(
                        {
                            "name": self.reference,
                            "account_id": self.receipts_id.id,
                            "debit": amount,
                        }
                    ),
                    Command.create(
                        {
                            "name": self.reference,
                            "account_id": lines.account_id.id,
                            "partner_id": self.customer_id.id,
                            "credit": amount,
                        }
                    ),
                ],
            }
        )
        move.action_post()
        (
            lines | move.line_ids.filtered(lambda l: l.account_id == lines.account_id)
        ).reconcile()
        if not invoice.currency_id.is_zero(invoice.amount_residual):
            raise UserError(self.env._("The payment could not be matched exactly."))
        self.sudo().write({"booking_id": move.id})
        return True
