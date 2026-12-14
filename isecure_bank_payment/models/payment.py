# SPDX-License-Identifier: AGPL-3.0-or-later
import base64

from odoo import api, fields, models
from odoo.addons.isecure_bank_statement.models import gateway
from odoo.addons.isecure_bank_statement.models.camt import MAX_BYTES, Hold, require
from odoo.exceptions import AccessError, UserError

from . import feedback, processing, sepa
from .order import banking_day, operator, route_digest


class Payment(models.Model):
    _name = "isecure.payment"
    _description = "ISECure payment submission"
    _check_company_auto = True
    _rec_name = "order_id"
    _order = "id desc"

    order_id = fields.Many2one(
        "account.payment.order", required=True, ondelete="restrict", check_company=True
    )
    connection_id = fields.Many2one(
        "isecure.bank.connection",
        required=True,
        ondelete="restrict",
        check_company=True,
    )
    company_id = fields.Many2one(related="connection_id.company_id", store=True, index=True)
    bank = fields.Selection(related="connection_id.bank")
    iban = fields.Char(related="connection_id.iban")
    message = fields.Char(required=True, string="Message ID")
    created = fields.Char(required=True)
    count = fields.Integer(string="Payments")
    amount = fields.Float(string="Total EUR", digits=(16, 2))
    digest = fields.Char(required=True, string="SHA-256")
    route_digest = fields.Char(required=True)
    source_digest = fields.Char(readonly=True)
    processing_profile_id = fields.Char(readonly=True)
    processing_profile_revision = fields.Char(readonly=True)
    processing_order_id = fields.Char(readonly=True)
    processing_order_revision = fields.Char(readonly=True)
    processing_artifact_id = fields.Char(readonly=True)
    channel_hash = fields.Char(required=True)
    payload = fields.Binary(required=True, attachment=False)
    file_name = fields.Char(required=True)
    preview = fields.Text()
    upload_type = fields.Char(required=True)
    feedback_type = fields.Char(required=True)
    signatures = fields.Text(groups="base.group_system")
    approved_by = fields.Many2one("res.users")
    approved_at = fields.Datetime()
    attempted_at = fields.Datetime()
    state = fields.Selection(
        [
            ("draft", "Review & sign"),
            ("queued", "Approved"),
            ("unknown", "Verify delivery"),
            ("blocked", "Stopped before upload"),
            ("sent", "Awaiting bank report"),
            ("pending", "Bank processing"),
            ("rejected", "Rejected"),
            ("review", "Review report"),
            ("completed", "Execution reported"),
            ("cancelled", "Cancelled"),
        ],
        required=True,
        default="draft",
        index=True,
    )
    note = fields.Char()
    last_check = fields.Char(string="Last report check")
    response_code = fields.Char(string="Upload response")
    receipt = fields.Binary(attachment=False, string="Original upload receipt")
    reports = fields.One2many("isecure.payment.report", "payment_id", readonly=True)
    _one_order = models.Constraint("UNIQUE(order_id)", "Order already prepared.")
    _one_message = models.Constraint("UNIQUE(message)", "Payment message already prepared.")
    _one_document = models.Constraint("UNIQUE(digest)", "File already prepared.")

    next_step = fields.Char(compute="_next_step")

    @api.depends("state", "order_id.state", "note", "browser_signing", "signing_summary")
    def _next_step(self):
        for item in self:
            item.next_step = {
                "draft": item.signing_summary.splitlines()[0]
                if item.browser_signing
                else self.env._("Sign externally and attach signatures."),
                "queued": self.env._("Wait for the scheduled upload."),
                "unknown": self.env._("Confirm delivery with the bank. Do not retry."),
                "blocked": self.env._("Check the settings and cancel the unsent file."),
                "pending": self.env._("Wait for the next bank report."),
                "sent": self.env._("Wait for the first bank report."),
                "cancelled": self.env._("Closed before sending."),
                "completed": (
                    self.env._("Match the bank statement in Odoo.")
                    if item.order_id.state == "uploaded"
                    else self.env._("Verify execution, then post and reconcile.")
                ),
                "review": self.env._("Check the original reports with the bank."),
                "rejected": self.env._("Review the rejection before correcting the payment."),
            }.get(item.state, item.note)

    def _open(self):
        self.ensure_one()
        self.check_access("read")
        return {
            "type": "ir.actions.act_window",
            "res_model": self._name,
            "res_id": self.id,
            "view_mode": "form",
            "target": "current",
        }

    def _validate_order(self, *, accounting=False):
        self.ensure_one()
        self.order_id.lock_for_update()
        self.order_id.payment_ids.lock_for_update()
        self.order_id.payment_line_ids.lock_for_update()
        self.order_id.payment_ids.partner_bank_id.lock_for_update()
        conn = self.connection_id
        conn._acquire()
        try:
            require(
                self.order_id.state == "generated",
                "The payment order is no longer ready.",
            )
            profile = gateway.read_profile(conn)
            if not accounting:
                from .signing import policy

                require(
                    (policy(profile) or False) == (self.signing_policy or False),
                    "The signing policy changed. Cancel and prepare a new order.",
                )
            config = sepa.route(conn.bank, profile)
            require(
                route_digest(profile, config, self.order_id) == self.route_digest,
                "The payment route has changed.",
            )
            data = base64.b64decode(self.with_context(bin_size=False).payload, validate=True)
            require(sepa.digest(data) == self.digest, "Stored payment file changed.")
            today = banking_day(self.attempted_at) if accounting else banking_day()
            if self.source_digest:
                kind, body = processing.source(self.order_id, conn, today)
                selected = (
                    self.processing_profile_id,
                    self.processing_profile_revision,
                )
                require(
                    (accounting or processing.binding(profile, kind) == selected)
                    and processing.fingerprint(body, self.route_digest, selected)
                    == self.source_digest,
                    "Processing profile or order changed. Do not send this file.",
                )
            else:
                require(
                    accounting,
                    "Cancel this unsent legacy file and prepare a new order with Processing.",
                )
                payments = self.order_id.payment_ids
                require(
                    payments
                    and all(
                        p.state == "draft"
                        and p.currency_id.name == "EUR"
                        and p.partner_bank_id.allow_out_payment
                        for p in payments
                    ),
                    "Check the original payment details.",
                )
                body = {
                    "transfers": [
                        {
                            "external_id": str(p.id),
                            "money": {"amount": str(p.amount)},
                            "creditor_account": {"iban": p.partner_bank_id.sanitized_acc_number},
                            "date": p.payment_line_date.isoformat(),
                        }
                        for p in payments
                    ]
                }
            message, created, _, _ = sepa.verify(
                data, conn, body, today, legacy=not self.source_digest
            )
            require(
                message == self.message and created == self.created,
                "Payment file identity changed.",
            )
            return profile, data
        except Hold as exc:
            raise UserError(str(exc)) from None

    def _lock_operator(self):
        self.ensure_one()
        operator(self.env)
        self.check_access("read")
        self.order_id.check_access("write")
        self.order_id.lock_for_update()
        self.lock_for_update()

    order_state = fields.Selection(related="order_id.state")

    def action_post(self):
        self._lock_operator()
        return self.order_id.action_isecure_post()

    def action_cancel(self):
        self._lock_operator()
        if self.state not in ("draft", "queued", "blocked"):
            raise UserError(
                self.env._("You cannot cancel a file once an upload has been attempted.")
            )
        self.sudo().write({"state": "cancelled", "signatures": False})
        self.order_id.action_cancel()

    def action_sign(self):
        self._lock_operator()
        if self.state != "draft":
            raise UserError(self.env._("Only a new file can be signed."))
        return {
            "type": "ir.actions.act_window",
            "res_model": "isecure.payment.approval",
            "view_mode": "form",
            "target": "new",
            "context": {"default_payment_id": self.id},
        }

    def _approve(self, value):
        self._lock_operator()
        if not self.env.user.has_group("isecure_bank_payment.group_approver"):
            raise AccessError(self.env._("ISECure payment approval permission required."))
        if self.state != "draft":
            raise UserError(self.env._("This file is already approved or closed."))
        profile, _ = self._validate_order()
        if self.browser_signing or "signing" in profile:
            raise UserError(self.env._("Use Sign with PGP for this payment."))
        try:
            blocks = sepa.signatures(value)
        except Hold as exc:
            raise UserError(str(exc)) from None
        self._queue_approved("\n".join(blocks))

    def _queue_approved(self, signatures):
        self.sudo().write(
            {
                "state": "queued",
                "approved_by": self.env.uid,
                "approved_at": fields.Datetime.now(),
                "signatures": signatures,
            }
        )
        self.env.ref("isecure_bank_payment.send_files").sudo()._trigger()

    def _claim(self):
        self.ensure_one()
        if not self.try_lock_for_update() or self.state != "queued":
            return False
        try:
            self.with_user(self.approved_by)._check_approval()
        except (UserError, Hold):
            self.write(
                {
                    "state": "blocked",
                    "signatures": False,
                    "note": "Check approval, order details and server settings. No upload attempted.",
                }
            )
            return False
        self.write(
            {
                "state": "unknown",
                "attempted_at": fields.Datetime.now(),
                "note": "Check with the bank before taking further action. Never resubmit this file.",
            }
        )
        return True

    def _check_approval(self):
        operator(self.env)
        self.check_access("read")
        self.order_id.check_access("write")
        if not self.env.user.active or not self.env.user.has_group(
            "isecure_bank_payment.group_approver"
        ):
            raise AccessError(self.env._("Approval is no longer valid."))
        profile, payload = self._validate_order()
        self._check_signers(profile)
        return profile, payload

    def _send_claimed(self):
        # Only the claiming worker calls this, after committing the no-retry marker.
        self.lock_for_update()
        if self.state != "unknown" or not self.signatures:
            return
        started = False
        try:
            profile, payload = self.with_user(self.approved_by)._check_approval()
            blocks = sepa.signatures(self.signatures)
            with gateway.session(self.connection_id, profile=profile) as client:
                processing.check_before_upload(self, client, profile, banking_day())
                started = True
                result = client.upload_file_bytes(payload, self.file_name, self.upload_type, blocks)
                self._receipt(result)
        except (Hold, UserError):
            if not started:
                self.write(
                    {
                        "state": "blocked",
                        "attempted_at": False,
                        "note": "No upload attempted. Check the Data login and payment configuration.",
                    }
                )
        finally:
            self.signatures = False

    def _receipt(self, result):
        code = result.get("ResponseCode")
        if isinstance(code, str) and code.isascii() and code.isdigit() and len(code) <= 4:
            self.response_code = code
        if code == "00":
            self.write(
                {
                    "state": "sent",
                    "note": "Upload acknowledged. Awaiting bank feedback.",
                }
            )
        elif self.response_code:
            self.note = (
                f"Upload response {code}. Verify delivery with the bank before any new payment."
            )
        content = result.get("Content")
        if not content:
            return
        try:
            require(
                isinstance(content, str) and len(content) <= 4 * ((MAX_BYTES + 2) // 3),
                "Unexpected inline report.",
            )
            data = base64.b64decode("".join(content.split()), validate=True)
            require(len(data) <= MAX_BYTES, "Oversized report.")
            self.receipt = base64.b64encode(data)
            # Upload acknowledgements can contain a plain reference, e.g. the
            # hosted simulator. It is evidence of transport, never execution.
            if data and not data.lstrip().startswith(
                (b"<", b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff")
            ):
                return
            message, _ = feedback.parse(data)
            require(message == self.message, "Unexpected report identity.")
        except (Hold, ValueError):
            self.write(
                {
                    "state": "review",
                    "note": "The inline bank reply could not be matched. Verify with the bank.",
                }
            )
            return
        self._apply(self.connection_id, "inline:" + self.message, data)
        if code != "00":
            self.write(
                {
                    "state": "review",
                    "note": "Check the upload response and inline bank report together.",
                }
            )

    @api.model
    def _cron_send(self):
        cron = self.env["ir.cron"]
        for item in self.sudo().search([("state", "=", "queued")], order="id", limit=10):
            item = item.with_company(item.company_id)
            if item._claim():
                # Commit before the external side effect. A crash leaves an unresolved
                # attempt for a human to investigate, never another queued upload.
                cron._commit_progress(0)
                item._send_claimed()
            if not cron._commit_progress(1):
                break
