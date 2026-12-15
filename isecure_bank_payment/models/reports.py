# SPDX-License-Identifier: AGPL-3.0-or-later
import base64
from datetime import timedelta

from odoo import api, fields, models
from odoo.addons.isecure_bank_statement.models import gateway
from odoo.addons.isecure_bank_statement.models.camt import Hold, require
from odoo.exceptions import UserError

from . import feedback, sepa
from .order import channel_digest


class FeedbackConnection(models.Model):
    _inherit = "isecure.bank.connection"

    feedback_polled_at = fields.Datetime(readonly=True, copy=False)
    submission_ids = fields.One2many("isecure.payment", "connection_id", readonly=True)


class BankFeedback(models.Model):
    _inherit = "isecure.payment"

    def action_feedback(self):
        self._lock_operator()
        if not self.attempted_at:
            raise UserError(self.env._("No upload has been attempted."))
        self.connection_id._acquire()
        self.sudo()._collect()

    def _collect(self):
        conn = self.connection_id
        Report = self.env["isecure.payment.report"]
        try:
            profile = gateway.read_profile(conn)
            config = sepa.route(conn.bank, profile)
            require(
                channel_digest(profile) == self.channel_hash,
                "The Data account changed. Verify the connection before collecting reports.",
            )
            require(config["feedback"] == self.feedback_type, "Bank report file type changed.")
            with gateway.session(conn, profile=profile) as client:
                refs = gateway.references(client, self.feedback_type)
                known = set(
                    Report.search(
                        [("connection_id", "=", conn.id), ("reference", "in", refs)]
                    ).mapped("reference")
                )
                for ref in [r for r in refs if r not in known][:20]:
                    data = client.download_file_bytes(self.feedback_type, ref)
                    self._apply(conn, ref, data, channel=self.channel_hash)
        except Hold as exc:
            result = str(exc)
        else:
            result = self.env._("Checked bank payment reports.")
        self.search(
            [
                ("connection_id", "=", conn.id),
                ("channel_hash", "=", self.channel_hash),
                ("attempted_at", "!=", False),
            ]
        ).write({"last_check": result})

    @api.model
    def _apply(self, conn, ref, data, *, channel=None):
        values = {"connection_id": conn.id, "reference": ref, "digest": sepa.digest(data)}
        try:
            message, report = feedback.parse(data)
            item = self.search(
                [
                    ("connection_id", "=", conn.id),
                    ("message", "=", message),
                    ("attempted_at", "!=", False),
                ],
                limit=1,
            )
            if item and (not channel or item.channel_hash == channel):
                item.lock_for_update()
                values.update(payment_id=item.id, original=base64.b64encode(data))
                state, detail = feedback.evaluate(
                    report, base64.b64decode(item.with_context(bin_size=False).payload)
                )
                values["detail"] = detail
                next_state = feedback.transition(item.state, state)
                if next_state == "review":
                    detail = "Review the original reports with the bank. " + detail
                elif next_state == "rejected":
                    detail = (
                        "Bank rejection. Check the report before correcting the payment. " + detail
                    )
                elif next_state == "completed":
                    detail = "Execution reported. Verify the journal before posting."
                else:
                    detail = "Processing at the bank. " + detail
                item.write({"state": next_state, "note": detail})
            else:
                values["detail"] = "No matching ISECure submission."
        except Hold as exc:
            values["detail"] = str(exc)
            if values.get("payment_id"):
                item.write({"state": "review", "note": str(exc)})
        self.env["isecure.payment.report"].create(values)

    @api.model
    def _cron_feedback(self):
        # Select one channel per connection. Keep unresolved attempts eligible
        # even when a bank takes more than a week to deliver the final report.
        eligible = [
            ("attempted_at", "!=", False),
            "|",
            ("state", "in", ["unknown", "sent", "pending", "review"]),
            ("attempted_at", ">=", fields.Datetime.now() - timedelta(days=7)),
        ]
        domain = [("enabled", "=", True), ("submission_ids", "any", eligible)]
        conns = (
            self.env["isecure.bank.connection"]
            .sudo()
            .search(domain, order="feedback_polled_at asc nulls first,id", limit=10)
        )
        for conn in conns:
            if not conn.try_lock_for_update() or not conn.filtered_domain(domain):
                continue
            conn = conn.with_company(conn.company_id)
            item = (
                self.sudo()
                .with_company(conn.company_id)
                .search(
                    [("connection_id", "=", conn.id), *eligible],
                    order="attempted_at desc,id desc",
                    limit=1,
                )
            )
            if not item:
                continue
            try:
                with self.env.cr.savepoint():
                    conn._acquire()
                    item._collect()
            except UserError:
                item.write(
                    {"last_check": self.env._("Check payment connection and journal settings.")}
                )
            conn.feedback_polled_at = fields.Datetime.now()
            if self.env.context.get("cron_id") and not self.env["ir.cron"]._commit_progress(1):
                break


class Report(models.Model):
    _name = "isecure.payment.report"
    _description = "Payment report"
    _order = "id desc"
    _check_company_auto = True
    payment_id = fields.Many2one("isecure.payment", ondelete="restrict", check_company=True)
    connection_id = fields.Many2one("isecure.bank.connection", required=True, ondelete="restrict")
    company_id = fields.Many2one(related="connection_id.company_id", store=True, index=True)
    reference = fields.Char(required=True)
    digest = fields.Char(required=True)
    original = fields.Binary(attachment=False)
    detail = fields.Char()
    _one_report = models.Constraint("UNIQUE(connection_id,reference)", "Report already received.")
