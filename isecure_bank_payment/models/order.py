# SPDX-License-Identifier: AGPL-3.0-or-later
import base64
import json
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from odoo import api, fields, models
from odoo.addons.isecure_bank_statement.models import gateway
from odoo.addons.isecure_bank_statement.models.camt import Hold
from odoo.exceptions import AccessError, UserError

from . import processing, sepa


def banking_day(instant=None):
    return (
        (instant or datetime.now(timezone.utc))
        .replace(tzinfo=timezone.utc)
        .astimezone(ZoneInfo("Europe/Helsinki"))
        .date()
    )


def operator(env):
    if not (
        env.user.has_group("account.group_account_manager")
        and env.user.has_group("account_payment_order.group_account_payment")
    ):
        raise AccessError(env._("Accounting manager and Payments access required."))


def channel_digest(profile):
    data = profile.get("data", {})
    identity = {k: data.get(k) for k in ("company", "email", "api_key")}
    return sepa.digest(json.dumps(identity, sort_keys=True).encode())


def route_digest(profile, config, order):
    # A profile alias can be reused during credential rotation. Bind the approved
    # bytes to the actual Data account and source journal items as well.
    binding = {
        "channel": channel_digest(profile),
        "route": config,
        "mode": order.payment_mode_id.id,
        "lines": sorted(
            (
                line.id,
                line.move_line_id.id,
                line.partner_id.id,
                line.partner_bank_id.id,
                line.amount_currency,
                line.currency_id.id,
                line.communication,
                line.payment_ids.ids,
            )
            for line in order.payment_line_ids
        ),
        "payments": sorted(
            (
                pay.id,
                pay.partner_id.id,
                pay.destination_account_id.id,
                pay.payment_method_line_id.id,
            )
            for pay in order.payment_ids
        ),
    }
    return sepa.digest(json.dumps(binding, sort_keys=True).encode())


class Order(models.Model):
    _inherit = "account.payment.order"

    isecure_ids = fields.One2many(
        "isecure.payment",
        "order_id",
        string="Bank submissions",
        readonly=True,
        copy=False,
    )

    isecure_bound = fields.Boolean(compute="_compute_isecure_bound", compute_sudo=True)

    @api.depends("isecure_ids")
    def _compute_isecure_bound(self):
        for order in self:
            order.isecure_bound = bool(order.isecure_ids)

    def action_isecure_prepare(self):
        self.ensure_one()
        operator(self.env)
        self.check_access("write")
        self.lock_for_update()
        if self.isecure_ids:
            return self.isecure_ids._open()
        if self.state != "open":
            raise UserError(self.env._("Confirm a new payment order first."))
        conn = self.env["isecure.bank.connection"].search([("journal_id", "=", self.journal_id.id)])
        if not conn:
            raise UserError(self.env._("Create an ISECure bank connection for this journal first."))
        conn._acquire()
        from .signing import policy

        try:
            profile = gateway.read_profile(conn)
            config = sepa.route(conn.bank, profile)
            rule = policy(profile)
            today = banking_day()
            kind, body = processing.source(self, conn, today)
            selected = processing.binding(profile, kind)
            route = route_digest(profile, config, self)
            source_digest = processing.fingerprint(body, route, selected)
            result = processing.prepare(conn, profile, kind, body, selected, source_digest)
            payload = result.content
            message, created, rows, total = sepa.verify(payload, conn, body, today)
        except Hold as exc:
            raise UserError(str(exc)) from None
        self.write(
            {
                "state": "generated",
                "date_generated": fields.Date.context_today(self),
                "generated_user_id": self.env.uid,
            }
        )
        delivery = (
            self.env["isecure.payment"]
            .with_context({}, allowed_company_ids=[conn.company_id.id])
            .sudo()
            .create(
                {
                    "order_id": self.id,
                    "browser_signing": bool(rule),
                    "signing_policy": rule or False,
                    "signing_summary": self.env["isecure.payment"]._progress(rule, {})
                    if rule
                    else False,
                    "connection_id": conn.id,
                    "message": message,
                    "created": created,
                    "amount": float(total),
                    "count": len(rows),
                    "digest": sepa.digest(payload),
                    "payload": base64.b64encode(payload),
                    "file_name": message + ".xml",
                    "preview": "\n".join(
                        f"{day}   {amount:>14} EUR   {name}   {iban}   ·   {key}"
                        for day, name, iban, amount, key in rows
                    ),
                    "route_digest": route,
                    "source_digest": source_digest,
                    "processing_profile_id": result.profile_id,
                    "processing_profile_revision": result.profile_revision,
                    "processing_order_id": result.order_id,
                    "processing_order_revision": result.order_revision_id,
                    "processing_artifact_id": result.artifact_id,
                    "channel_hash": channel_digest(profile),
                    "upload_type": config["upload"],
                    "feedback_type": config["feedback"],
                }
            )
        )
        return delivery.with_env(self.env)._open()

    def write(self, vals):
        protected = {
            "state",
            "journal_id",
            "payment_mode_id",
            "payment_type",
            "payment_line_ids",
            "payment_ids",
            "name",
        }
        if protected.intersection(vals):
            self.lock_for_update()
            for order in self:
                submission = order.sudo().isecure_ids
                if submission and not (
                    submission.state == "cancelled" and vals.get("state") == "cancel"
                ):
                    raise UserError(
                        self.env._(
                            "This order is bound to an ISECure file. Review its bank status first."
                        )
                    )
        return super().write(vals)

    def action_cancel(self):
        self.lock_for_update()
        if any(o.sudo().isecure_ids and o.sudo().isecure_ids.state != "cancelled" for o in self):
            raise UserError(self.env._("Use the bank submission to cancel an unsent file."))
        return super().action_cancel()

    def post_and_reconcile(self):
        self.lock_for_update()
        if any(o.sudo().isecure_ids for o in self):
            raise UserError(
                self.env._(
                    "Use the ISECure submission to confirm accounting after bank completion."
                )
            )
        return super().post_and_reconcile()

    def action_isecure_post(self):
        self.ensure_one()
        operator(self.env)
        self.check_access("write")
        self.lock_for_update()
        item = self.isecure_ids
        if not item or item.state != "completed" or self.state != "generated":
            raise UserError(
                self.env._("Wait for a complete bank execution report and verify your journal.")
            )
        item.lock_for_update()
        item._validate_order(accounting=True)
        super().post_and_reconcile()
        # Only this path may advance the OCA state of a bound order.
        return super().write({"state": "uploaded", "date_uploaded": banking_day(item.attempted_at)})
