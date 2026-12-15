# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bounded Odoo jobs. Neither job submits invoices or posts journal entries."""

from hashlib import sha256

from isecure_client import ResponseError

from odoo import api, fields, models
from odoo.addons.isecure_bank_statement.models import gateway
from odoo.addons.isecure_bank_statement.models.camt import Hold
from odoo.exceptions import UserError

from .connection import KIND


def batch(refs, history):
    """Prioritize new documents while reserving a slot for previously checked ones."""
    if len(refs) > 1000:
        raise ValueError
    current = {sha256(ref.encode()).hexdigest(): ref for ref in refs}
    prior = [key for key in history if key in current]
    seen = set(prior)
    new = [key for key in current if key not in seen]
    # The list of checked keys is ordered oldest first. Prioritize untried
    # documents on the next pass regardless of how Maventa sorts the listing.
    selected = (new[:4] + prior + new[4:])[:5]
    return current, selected, [k for k in prior if k not in selected] + selected


class ScheduledBills(models.Model):
    _inherit = "isecure.maventa.source"

    collect_bills = fields.Boolean(string="Collect draft bills automatically", copy=False)
    track_deliveries = fields.Boolean(string="Check delivery status automatically", copy=False)
    last_poll = fields.Datetime(readonly=True, copy=False, string="Last automatic collection")
    poll_result = fields.Char(readonly=True, copy=False, string="Collection result")
    last_problem = fields.Datetime(readonly=True, copy=False, string="Last collection issue")
    poll_history = fields.Json(readonly=True, copy=False, groups="base.group_system")
    outstanding_issues = fields.Integer(
        string="Listed invoices needing review", readonly=True, copy=False
    )

    @api.constrains("collect_bills", "track_deliveries", "structured", "connection_id")
    def _check_schedule(self):
        for source in self:
            bank = source.connection_id.bank
            if (
                source.track_deliveries or (source.collect_bills and source.structured)
            ) and bank != "maventa":
                raise UserError(
                    self.env._("Choose a dedicated Maventa connection for XML and delivery checks.")
                )
            if source.collect_bills and bank not in ("maventa", "nordea", "osuuspankki"):
                raise UserError(
                    self.env._("Choose a Maventa-enabled connection for automatic collection.")
                )

    def _scheduled_batch(self):
        self._begin()
        self._check_accounts()
        if self.structured:
            self._check_structured()
        history = self.sudo().poll_history or {}
        created = skipped = 0
        with gateway.session(self.connection_id, provider="maventa") as client:
            current, selected, ordered = batch(
                gateway.references(client, KIND), history.get("checked", [])
            )
            issues = set(history.get("issues", [])).intersection(current)
            for key in selected:
                ref = current[key]
                # Session/transport failures roll back this source. An invalid
                # document rolls back only its own draft and import receipt.
                try:
                    with self.env.cr.savepoint():
                        raw = client.download_file_bytes(KIND, ref)
                        xml = self._details(client, ref, raw) if self.structured else None
                        move = (
                            None if self.structured and xml is None else self._import_bill(raw, xml)
                        )
                except (
                    ResponseError,
                    UserError,
                    KeyError,
                    ValueError,
                    TypeError,
                    AttributeError,
                    ArithmeticError,
                    OverflowError,
                    RecursionError,
                ):
                    issues.add(key)
                    skipped += 1
                else:
                    issues.discard(key)
                    created += int(bool(move))
        values = {
            "poll_history": {"checked": ordered, "issues": sorted(issues)},
            "outstanding_issues": len(issues),
            "poll_result": self.env._(
                "%(seen)s checked, %(created)s drafts, %(skipped)s skipped.",
                seen=len(selected),
                created=created,
                skipped=skipped,
            ),
        }
        if skipped:
            values["last_problem"] = fields.Datetime.now()
        self.sudo().write(values)

    @api.model
    def _cron_bills(self):
        domain = [
            ("enabled", "=", True),
            ("collect_bills", "=", True),
            ("connection_id.enabled", "=", True),
            ("connection_id.bank", "in", ["maventa", "nordea", "osuuspankki"]),
        ]
        for source in self.search(domain, order="last_poll asc nulls first,id", limit=10):
            if not source.connection_id.try_lock_for_update() or not source.try_lock_for_update():
                continue
            if not source.filtered_domain(domain):
                continue
            try:
                with self.env.cr.savepoint():
                    source.with_context(
                        {}, allowed_company_ids=[source.company_id.id]
                    )._scheduled_batch()
            except (Hold, UserError, ValueError):
                source.sudo().write(
                    {
                        "last_problem": fields.Datetime.now(),
                        "poll_result": self.env._(
                            "Collection paused. Check access and invoice settings, then run Import for review."
                        ),
                    }
                )
            source.sudo().write({"last_poll": fields.Datetime.now()})
            if self.env.context.get("cron_id") and not self.env["ir.cron"]._commit_progress(1):
                break


class ScheduledDelivery(models.Model):
    _inherit = "isecure.maventa.delivery"

    check_issue = fields.Char(readonly=True, copy=False, string="Status check issue")
    poll_at = fields.Datetime(readonly=True, copy=False)

    @api.model
    def _cron_deliveries(self):
        domain = [
            ("state", "in", ["unknown", "pending"]),
            ("source_id.enabled", "=", True),
            ("source_id.track_deliveries", "=", True),
            ("source_id.connection_id.enabled", "=", True),
            ("source_id.connection_id.bank", "=", "maventa"),
        ]
        for delivery in self.search(domain, order="poll_at asc nulls first,id", limit=10):
            # Keep the same lock order as interactive approval and refresh.
            if not delivery.move_id.try_lock_for_update() or not delivery.try_lock_for_update():
                continue
            if not delivery.filtered_domain(domain):
                continue
            try:
                with self.env.cr.savepoint():
                    delivery.with_company(delivery.company_id).action_refresh()
            except (Hold, UserError, ValueError):
                delivery.sudo().write(
                    {
                        "check_issue": self.env._(
                            "Could not confirm delivery. Check again in Maventa without resending."
                        )
                    }
                )
            delivery.sudo().write({"poll_at": fields.Datetime.now()})
            if self.env.context.get("cron_id") and not self.env["ir.cron"]._commit_progress(1):
                break
