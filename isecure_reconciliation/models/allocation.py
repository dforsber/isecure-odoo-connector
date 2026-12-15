# SPDX-License-Identifier: AGPL-3.0-or-later
"""Accountant-directed EUR allocations using OCA's native counterpart lines."""

from odoo import api, fields, models
from odoo.exceptions import UserError

from .connection import reference


def cents(value):
    return round(value * 100)


class Connection(models.Model):
    _inherit = "isecure.bank.connection"

    def action_allocate(self):
        self.ensure_one()
        self.check_access("write")
        self._require_bank()
        wizard = self.env["isecure.allocation"].create({"connection_id": self.id})
        return {
            "name": self.env._("Allocate bank payment"),
            "type": "ir.actions.act_window",
            "res_model": wizard._name,
            "view_mode": "form",
            "target": "new",
            "res_id": wizard.id,
        }


class Allocation(models.TransientModel):
    _name = "isecure.allocation"
    _description = "Allocate one statement line to posted provider documents"
    connection_id = fields.Many2one("isecure.bank.connection", required=True)
    company_id = fields.Many2one(related="connection_id.company_id")
    available_ids = fields.Many2many(
        "account.bank.statement.line", compute="_available"
    )
    line_id = fields.Many2one("account.bank.statement.line", string="Bank transaction")
    bank_amount = fields.Monetary(
        related="line_id.amount", currency_field="currency_id"
    )
    bank_ref = fields.Char(related="line_id.isecure_creditor_ref")
    currency_id = fields.Many2one(related="company_id.currency_id")
    part_ids = fields.One2many("isecure.allocation.part", "wizard_id")
    remaining = fields.Monetary(compute="_remaining", currency_field="currency_id")
    explanation = fields.Char(string="Remittance evidence")

    def _available(self):
        for row in self:
            row.available_ids = (
                row.connection_id.file_ids.statement_id.line_ids.filtered(
                    lambda l: not l.is_reconciled
                )
            )

    @api.depends("part_ids.amount", "line_id.amount")
    def _remaining(self):
        for row in self:
            row.remaining = (
                abs(cents(row.bank_amount)) - sum(cents(p.amount) for p in row.part_ids)
            ) / 100

    def _candidate(self, entry, bank, share):
        move = entry.move_id
        error = UserError(
            self.env._(
                "Check the original document, supplier, account, date and open balance."
            )
        )
        if (
            not move
            or entry.company_id != self.company_id
            or not entry.connection_id.enabled
            or entry.connection_id != self.connection_id
            and (
                self.connection_id.bank == "simulator"
                or entry.connection_id.bank != entry.provider
            )
        ):
            raise error
        move.check_access("read")
        move.lock_for_update()
        if (
            move.company_id != self.company_id
            or move.currency_id != self.currency_id
            or move.state != "posted"
            or not entry.date <= move.date <= bank.date
            or not entry.payment_ref
            or not entry.account_id.reconcile
            or bank.amount * entry.amount <= 0
            or share <= 0
        ):
            raise error
        if entry.provider == "maventa":
            if (
                move.move_type != "in_invoice"
                or move.partner_id != entry.partner_id
                or move.ref != entry.summary
                or move.invoice_date != entry.date
                or reference(move.payment_reference) != entry.payment_ref
                or cents(move.amount_total) != -cents(entry.amount)
                or entry.account_id.account_type != "liability_payable"
            ):
                raise error
        elif entry.provider == "mobilepay":
            if (
                move.move_type != "entry"
                or reference(move.ref) != entry.payment_ref
                or entry.account_id.account_type != "asset_current"
            ):
                raise error
        else:
            raise error
        if (
            bank.partner_id
            and bank.partner_id.commercial_partner_id
            != entry.partner_id.commercial_partner_id
        ):
            raise error
        target = move.line_ids.filtered(
            lambda l, account=entry.account_id: l.account_id == account
        )
        if len(target) != 1 or not target.try_lock_for_update():
            raise error
        if (
            target.currency_id != self.currency_id
            or cents(target.balance) != cents(entry.amount)
            or target.amount_residual * bank.amount <= 0
            or abs(cents(target.amount_residual)) < share
            or target.reconciled
        ):
            raise error
        return target

    def action_apply(self):
        self.ensure_one()
        self = self.with_context({}, allowed_company_ids=[self.env.company.id])
        self.check_access("write")
        self.lock_for_update()
        conn = self.connection_id
        conn._acquire()
        conn._require_bank()
        bank = self.line_id
        parts = self.part_ids
        entries = parts.entry_id
        if (
            not bank
            or not 1 <= len(parts) <= 100
            or len(entries) != len(parts)
            or len(entries.move_id) != len(parts)
            or len(entries.connection_id) != 1
            or len(entries.account_id) != 1
            or len(set(entries.mapped("provider"))) != 1
            or len({e.partner_id.id for e in entries}) > 1
        ):
            raise UserError(
                self.env._(
                    "Choose distinct documents from a single source, partner and account."
                )
            )
        parts.lock_for_update()
        entries.check_access("read")
        entries.lock_for_update()
        bank.check_access("write")
        bank.lock_for_update()
        files = conn.file_ids.filtered(
            lambda f: f.statement_id and f.statement_id == bank.statement_id
        )
        if (
            len(files) != 1
            or files.state != "imported"
            or files.conflict_digest
            or not files.posted_identity
            or bank.journal_id != conn.journal_id
            or bank.company_id != self.env.company
            or self.company_id != self.env.company
            or self.currency_id.name != "EUR"
            or bank.currency_id != self.currency_id
            or bank.foreign_currency_id
            or bank.state != "posted"
            or bank.is_reconciled
            or not bank.amount
            or self.remaining
        ):
            raise UserError(
                self.env._(
                    "Use one open imported EUR transaction. Allocate its full absolute amount."
                )
            )
        ambiguous = len(parts) > 1 or bank.isecure_creditor_ref != entries.payment_ref
        if not ambiguous:
            ambiguous = (
                self.env["isecure.provider.entry"].search_count(
                    [
                        ("company_id", "=", self.company_id.id),
                        ("payment_ref", "=", entries.payment_ref),
                    ],
                    limit=2,
                )
                > 1
                or len(
                    conn.file_ids.statement_id.line_ids.filtered(
                        lambda row: (
                            not row.is_reconciled
                            and row.isecure_creditor_ref == bank.isecure_creditor_ref
                        )
                    )
                )
                > 1
            )
        if ambiguous and not (self.explanation or "").strip():
            raise UserError(
                self.env._(
                    "Identify the remittance evidence for this combined, ambiguous or unmatched payment."
                )
            )
        data = bank.reconcile_data_info
        if sorted(item["kind"] for item in data["data"]) != ["liquidity", "suspense"]:
            raise UserError(self.env._("Review the existing OCA proposal first."))
        sign = 1 if bank.amount > 0 else -1
        auxiliary = data["reconcile_auxiliary_id"]
        proposal = [item for item in data["data"] if item["kind"] == "liquidity"]
        expected = []
        for part in parts.sorted(lambda row: row.entry_id.move_id.id):
            share = cents(part.amount)
            target = self._candidate(part.entry_id, bank, share)
            auxiliary, rows = bank._get_reconcile_line(
                target,
                "other",
                is_counterpart=True,
                max_amount=sign * share / 100,
                reconcile_auxiliary_id=auxiliary,
                move=True,
            )
            if len(rows) != 1 or rows[0]["kind"] != "other":
                raise UserError(
                    self.env._("Extra differences must be reviewed manually.")
                )
            proposal += rows
            expected.append((target, cents(target.amount_residual) - sign * share))
        with self.env.cr.savepoint():
            bank.reconcile_data_info = bank._recompute_suspense_line(
                proposal, auxiliary, bank.manual_reference
            )
            bank.can_reconcile = bank.reconcile_data_info.get("can_reconcile", False)
            if not bank.can_reconcile:
                raise UserError(self.env._("Allocations do not balance."))
            bank.reconcile_bank_line()
            if not bank.is_reconciled or any(
                cents(target.amount_residual) != balance for target, balance in expected
            ):
                raise UserError(
                    self.env._(
                        "Unexpected residuals. The entire allocation was rolled back."
                    )
                )
            if self.explanation:
                bank.move_id.message_post(
                    body=self.env._("Payment allocation evidence: %s", self.explanation)
                )
        return {"type": "ir.actions.act_window_close"}


class AllocationPart(models.TransientModel):
    _name = "isecure.allocation.part"
    _description = "Amount allocated to a single provider document"
    wizard_id = fields.Many2one("isecure.allocation", required=True, ondelete="cascade")
    entry_id = fields.Many2one(
        "isecure.provider.entry", required=True, string="Provider document"
    )
    payment_ref = fields.Char(related="entry_id.payment_ref")
    move_id = fields.Many2one(related="entry_id.move_id")
    partner_id = fields.Many2one(related="entry_id.partner_id")
    currency_id = fields.Many2one(related="wizard_id.currency_id")
    amount = fields.Monetary(required=True, string="Apply EUR")
    residual = fields.Monetary(compute="_residual", string="Open EUR")

    @api.depends("entry_id", "entry_id.move_id.line_ids.amount_residual")
    def _residual(self):
        for part in self:
            entry = part.entry_id
            part.residual = abs(
                sum(
                    entry.move_id.line_ids.filtered(
                        lambda l, account=entry.account_id: l.account_id == account
                    ).mapped("amount_residual")
                )
            )
