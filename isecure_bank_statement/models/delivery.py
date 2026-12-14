# SPDX-License-Identifier: AGPL-3.0-or-later
import base64
from decimal import Decimal
from hashlib import sha256

from odoo import fields, models
from odoo.exceptions import UserError

from . import camt
from .camt import Hold, require


class Delivery(models.Model):
    _name = "isecure.bank.file"
    _description = "ISECure statement delivery"
    _rec_name = "reference"
    _order = "id desc"
    _check_company_auto = True

    connection_id = fields.Many2one("isecure.bank.connection", required=True, ondelete="restrict")
    company_id = fields.Many2one(related="connection_id.company_id", store=True, index=True)
    journal_id = fields.Many2one(related="connection_id.journal_id", store=True)
    reference = fields.Char(required=True)
    state = fields.Selection(
        [
            ("pending", "Queued"),
            ("ready", "Review & import"),
            ("empty", "Balance only"),
            ("imported", "Imported"),
            ("duplicate", "Duplicate"),
            ("hold", "Needs attention"),
        ],
        default="pending",
        required=True,
        index=True,
    )
    issue = fields.Char()
    checked_at = fields.Datetime()
    statement_ref = fields.Char(string="Statement ID")
    statement_date = fields.Date()
    line_count = fields.Integer(string="Bookings")
    opening = fields.Float(string="Opening EUR", digits=(16, 2))
    closing = fields.Float(string="Closing EUR", digits=(16, 2))
    preview = fields.Text()
    digest = fields.Char(string="SHA-256")
    conflict_digest = fields.Char(string="Changed SHA-256")
    original = fields.Binary(attachment=False, copy=False)
    statement_id = fields.Many2one(
        "account.bank.statement", ondelete="restrict", check_company=True
    )
    # Only posted deliveries acquire this key. A second delivery can retain its own evidence.
    posted_identity = fields.Char(copy=False)

    _reference = models.Constraint(
        "UNIQUE(connection_id, reference)", "This delivery is already tracked."
    )
    _identity = models.Constraint(
        "UNIQUE(connection_id, posted_identity)", "This statement was already imported."
    )

    def action_fetch(self):
        self.ensure_one()
        self.check_access("read")
        self.connection_id._acquire()
        self.connection_id._collect(files=self)

    def _receive(self, payload):
        self.ensure_one()
        digest = sha256(payload).hexdigest()
        now = fields.Datetime.now()
        if self.digest and self.digest != digest:
            self.sudo().write(
                {
                    "checked_at": now,
                    "conflict_digest": digest,
                    "issue": self.env._(
                        "The bank reused this reference for changed content. Compare with the bank before proceeding."
                    ),
                    "state": "imported" if self.statement_id else "hold",
                }
            )
            return
        if self.conflict_digest:
            return
        if self.statement_id:
            self.sudo().write({"checked_at": now, "issue": False})
            return
        conn = self.connection_id
        updates = {"checked_at": now, "digest": digest, "issue": False}
        try:
            info = camt.inspect(payload, conn.iban, conn.start_date)
            # Only make a file available once its account has been verified.
            updates.update(
                original=base64.b64encode(payload),
                statement_ref=info.identifier,
                statement_date=info.closing_date,
                line_count=len(info.entries),
                opening=float(info.opening),
                closing=float(info.closing),
                preview="\n".join(
                    f"{e.booked}    {e.amount:>15,.2f} EUR    {e.reference}" for e in info.entries
                ),
            )
            other = self.search(
                [
                    ("connection_id", "=", conn.id),
                    ("id", "!=", self.id),
                    ("statement_ref", "=", info.identifier),
                    ("state", "!=", "duplicate"),
                ],
                limit=1,
            )
            if other:
                require(
                    other.digest == digest,
                    "The same statement ID has different contents. Compare both deliveries.",
                )
                updates.update(
                    state="duplicate",
                    issue=self.env._("Identical statement already received. No import needed."),
                )
            else:
                updates["state"] = "ready" if info.entries else "empty"
            if not conn.last_date or info.closing_date > conn.last_date:
                conn.sudo().write({"last_date": info.closing_date})
        except Hold as exc:
            updates.update(state="hold", issue=str(exc))
        self.sudo().write(updates)

    def action_import(self):
        self.ensure_one()
        self.check_access("read")
        conn = self.connection_id
        conn._acquire()
        if self.statement_id:
            return self.action_open_statement()
        if not self.env["account.bank.statement"].has_access("create"):
            raise UserError(
                self.env._("Ask an administrator for Basic accounting rights before importing.")
            )
        if self.state != "ready" or self.conflict_digest:
            raise UserError(self.env._("Only a reviewed, unchanged statement can be imported."))
        try:
            with self.env.cr.savepoint():
                self.with_context({}, allowed_company_ids=[self.company_id.id])._post()
        except Hold as exc:
            self.sudo().write({"state": "hold", "issue": str(exc)})
            return False
        return self.action_open_statement()

    def _post(self):
        self.ensure_one()
        journal = self.journal_id
        journal.lock_for_update()
        journal.bank_account_id.lock_for_update()
        self.connection_id._validate_binding()
        payload = base64.b64decode(self.with_context(bin_size=False).original, validate=True)
        require(
            sha256(payload).hexdigest() == self.digest, "Stored file changed. Stop and investigate."
        )
        info = camt.inspect(payload, self.connection_id.iban, self.connection_id.start_date)
        require(
            info.entries and info.identifier == self.statement_ref,
            "Statement identity changed. Review the file.",
        )
        others = self.search(
            [
                ("connection_id", "=", self.connection_id.id),
                ("id", "!=", self.id),
                ("statement_ref", "=", info.identifier),
            ]
        )
        require(
            not any(f.statement_id or f.digest != self.digest or f.conflict_digest for f in others),
            "Conflicting delivery. Review the other file before importing.",
        )
        lines = self.env["account.bank.statement.line"]
        dates = [entry.booked for entry in info.entries]
        overlapping = lines.search(
            [
                ("journal_id", "=", journal.id),
                ("date", ">=", min(dates)),
                ("date", "<=", info.closing_date),
            ]
        )
        tracked = self.search(
            [("journal_id", "=", journal.id), ("statement_id", "in", overlapping.statement_id.ids)]
        ).statement_id
        require(
            not (overlapping - tracked.line_ids),
            "This journal already contains another feed for the period. Review the cutover.",
        )
        parser = self.env["account.statement.import.camt.parser"]
        try:
            values = camt.oca_values(parser, info)
        except (ValueError, KeyError, TypeError, IndexError, AttributeError, OverflowError):
            raise Hold("CAMT mapping failed. Check transaction details with the bank.") from None
        values["reference"] = info.identifier
        wizard = self.env["account.statement.import"]
        wizard._complete_stmts_vals([values], journal, self.connection_id.iban)
        keys = [line["unique_import_id"] for line in values["transactions"]]
        require(
            not lines.search_count([("unique_import_id", "in", keys)], limit=1),
            "Bank entry already present. Check the original and the existing statement.",
        )
        result = {"statement_ids": [], "notifications": []}
        wizard._create_bank_statements([values], result)
        require(
            len(result["statement_ids"]) == 1 and not result["notifications"],
            "Partial import prevented. Check the journal for existing entries.",
        )
        statement = self.env["account.bank.statement"].browse(result["statement_ids"][0])
        actual = {
            line.unique_import_id: (line.date, Decimal(str(line.amount)))
            for line in statement.line_ids
            if line.state == "posted"
        }
        expected = {
            key: (entry.booked, entry.amount) for key, entry in zip(keys, info.entries, strict=True)
        }
        require(
            statement.journal_id == journal
            and statement.company_id == self.company_id
            and len(statement.line_ids) == len(info.entries)
            and actual == expected
            and statement.date == info.closing_date
            and Decimal(str(statement.balance_start)) == info.opening
            and Decimal(str(statement.balance_end_real)) == info.closing,
            "Journal output differs from the original. No entries were retained.",
        )
        self.sudo().write(
            {
                "state": "imported",
                "posted_identity": info.identifier,
                "statement_id": statement.id,
                "issue": False,
            }
        )

        self._after_statement_import(info, keys, statement)

    def _after_statement_import(self, info, keys, statement):
        """Extension point after OCA has verified and posted the exact source entries."""

    def action_open_statement(self):
        self.ensure_one()
        self.check_access("read")
        self.statement_id.check_access("read")
        return {
            "type": "ir.actions.act_window",
            "res_model": "account.bank.statement",
            "view_mode": "form",
            "res_id": self.statement_id.id,
            "target": "current",
        }
