# SPDX-License-Identifier: AGPL-3.0-or-later
"""Validate a bank's existing Processing agreement without drafting an order."""

import hashlib
import json
import re
from uuid import UUID

from odoo import Command, api, fields, models
from odoo.addons.isecure_bank_statement.banks import PAYMENT_BANKS
from odoo.addons.isecure_bank_statement.models import gateway
from odoo.addons.isecure_bank_statement.models.camt import Hold
from odoo.exceptions import AccessError, UserError

from . import processing, sepa, signing
from .order import operator

KINDS = {"message_profile": "unstructured", "reference_profile": "creditor-reference"}
GROUP = "isecure_bank_payment.group_payment_setup"


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def authorize(conn):
    conn.ensure_one()
    conn.check_access("write")
    operator(conn.env)
    if not conn.env.user.has_group(GROUP):
        raise AccessError(conn.env._("Ask an administrator for ISECure payment setup access."))
    if (
        conn.company_id != conn.env.company
        or not conn.enabled
        or not conn.managed
        or conn.bank not in PAYMENT_BANKS
    ):
        raise UserError(
            conn.env._(
                "Choose a connected bank with a supported SEPA profile in the active company."
            )
        )
    conn._validate_binding()


class Access(models.Model):
    _inherit = "isecure.data.access"

    # No ACL on the vault. Only the validated action below can persist settings.
    payment_options = fields.Json(copy=False)

    def _read_access(self, connection):
        data = super()._read_access(connection)
        row = self.sudo().search([("connection_id", "=", connection.id)])
        if row.payment_options:
            data.update(row.payment_options)
        return data

    def _replace_access(self, connection, data):
        result = super()._replace_access(connection, data)
        self.sudo().search([("connection_id", "=", connection.id)]).write(
            {"payment_options": False}
        )
        return result


class Connection(models.Model):
    _inherit = "isecure.bank.connection"

    payment_supported = fields.Boolean(compute="_compute_payment_supported")

    @api.depends("bank")
    def _compute_payment_supported(self):
        for row in self:
            row.payment_supported = row.bank in PAYMENT_BANKS

    def action_payment_setup(self):
        authorize(self)
        try:
            settings = gateway.read_profile(self)
        except Hold as exc:
            raise UserError(str(exc)) from None
        rule = settings.get("signing", {})
        types = settings.get("payments", {})
        vals = dict(
            connection_id=self.id,
            upload=types.get("upload"),
            feedback=types.get("feedback"),
            count=rule.get("count", 1),
            signer_ids=[
                Command.create(
                    dict(user_id=int(uid), fingerprint=fp, mandatory=uid in rule["required"])
                )
                for uid, fp in rule.get("users", {}).items()
            ],
        )
        for name, kind in KINDS.items():
            vals[name] = settings.get("processing", {}).get(kind, {}).get("profile_id")
        wizard = self.env["isecure.payment.setup"].create(vals)
        wizard.write({"snapshot": wizard._snapshot()})
        return wizard._open()


class PaymentSetup(models.TransientModel):
    _name = "isecure.payment.setup"
    _description = "Set up payment approvals"

    connection_id = fields.Many2one(
        "isecure.bank.connection", required=True, readonly=True, ondelete="cascade"
    )
    journal_id = fields.Many2one(related="connection_id.journal_id")
    iban = fields.Char(related="connection_id.iban")
    company_id = fields.Many2one(related="connection_id.company_id")
    message_profile = fields.Char(string="Message profile ID")
    reference_profile = fields.Char(string="Reference profile ID")
    upload = fields.Char(string="Payment file type")
    feedback = fields.Char(string="Status report type")
    signer_ids = fields.One2many("isecure.payment.setup.signer", "wizard_id")
    count = fields.Integer(string="Signatures required", default=1, required=True)
    snapshot = fields.Char(readonly=True)
    checked = fields.Char(readonly=True)
    summary = fields.Text(readonly=True)

    def _open(self):
        return dict(
            type="ir.actions.act_window",
            name=self.env._("Payment settings"),
            res_model=self._name,
            res_id=self.id,
            views=[(False, "form")],
            target="new",
        )

    def _vault(self):
        return (
            self.env["isecure.data.access"]
            .sudo()
            .search([("connection_id", "=", self.connection_id.id)])
        )

    def _snapshot(self):
        row = self._vault()
        row.ensure_one()
        return digest([row.id, row.ciphertext, row.payment_options, self.connection_id.id])

    def _validate(self):
        self.ensure_one()
        self.check_access("write")
        conn = self.connection_id
        authorize(conn)
        conn._acquire()
        if self.snapshot != self._snapshot():
            raise UserError(
                self.env._("The connection or settings changed. Close and reopen Payment settings.")
            )
        if (
            self.env["isecure.payment"]
            .sudo()
            .search_count(
                [
                    ("connection_id", "=", conn.id),
                    ("state", "not in", ["cancelled", "rejected", "completed"]),
                ],
                limit=1,
            )
        ):
            raise UserError(
                self.env._("Resolve outstanding submissions before changing payment settings.")
            )
        if not conn.journal_id.bank_account_id.bank_id.bic:
            raise UserError(self.env._("Add the bank BIC to the journal’s bank account first."))
        labels = [self.upload, self.feedback]
        if self.upload == self.feedback or not all(
            re.fullmatch(r"[A-Za-z0-9._-]{1,64}", v or "") for v in labels
        ):
            raise UserError(self.env._("Enter two different file types from your bank agreement."))
        users, mandatory = {}, []
        for line in self.signer_ids:
            user = line.user_id.sudo()
            uid = str(user.id)
            fp = "".join((line.fingerprint or "").split()).upper()
            if (
                not user.active
                or user.share
                or conn.company_id not in user.company_ids
                or not user.has_group("isecure_bank_payment.group_approver")
                or not user.has_group("account.group_account_manager")
                or not user.has_group("account_payment_order.group_account_payment")
            ):
                raise UserError(
                    self.env._(
                        "Each signer needs company access, Accounting Manager, Payments and ISECure payment approval."
                    )
                )
            if uid in users or fp in users.values() or not re.fullmatch(r"[A-F0-9]{40}", fp):
                raise UserError(
                    self.env._(
                        "Use one row per signer and a different 40-character public key fingerprint for each."
                    )
                )
            users[uid] = fp
            if line.mandatory:
                mandatory.append(uid)
        if not 1 <= self.count <= len(users) <= 64 or len(mandatory) > self.count:
            raise UserError(
                self.env._(
                    "Choose at least one signature. Include all mandatory signers in the count."
                )
            )
        cfg = dict(
            payments=dict(upload=self.upload, feedback=self.feedback),
            processing={},
            signing=dict(users=users, required=sorted(mandatory), count=self.count),
        )
        signing.policy(cfg)
        ids = {}
        for name, kind in KINDS.items():
            if self[name]:
                try:
                    ids[kind] = str(UUID(self[name].strip()))
                except ValueError:
                    raise UserError(
                        self.env._("Copy the full profile ID from Processing.")
                    ) from None
        if not ids or len(ids) != len(set(ids.values())):
            raise UserError(
                self.env._(
                    "Enter at least one profile. Use separate IDs for messages and references."
                )
            )
        try:
            sepa.route(conn.bank, cfg)
            with processing.session(conn, gateway.read_profile(conn)) as client:
                for kind, key in ids.items():
                    remote = client.get_profile(key)
                    if not isinstance(remote, dict):
                        raise Hold("Processing returned an invalid profile.")
                    cfg["processing"][kind] = dict(
                        profile_id=key, profile_revision=remote.get("profile_revision")
                    )
                    processing.check_profile(conn, remote, processing.binding(cfg, kind), kind)
        except Hold as exc:
            raise UserError(str(exc)) from None
        except Exception:
            raise UserError(
                self.env._(
                    "Could not verify the profiles. Check Processing access and try again. No settings were saved."
                )
            ) from None
        return cfg

    def action_review(self):
        cfg = self._validate()
        summary = "\n".join(
            f"{kind} · {value['profile_id']} · revision {value['profile_revision']}"
            for kind, value in cfg["processing"].items()
        )
        self.write({"checked": digest(cfg), "summary": summary})
        return self._open()

    def action_edit(self):
        self.write({"checked": False, "summary": False})
        return self._open()

    def action_apply(self):
        cfg = self._validate()
        if self.checked != digest(cfg):
            raise UserError(
                self.env._("A profile or setting changed. Choose Edit and check again.")
            )
        self._vault().write({"payment_options": cfg})
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": self.env._("Payment settings saved"),
                "type": "success",
                "message": self.env._("No payment was sent. You can now prepare a payment order."),
                "next": {"type": "ir.actions.act_window_close"},
            },
        }


class PaymentSigner(models.TransientModel):
    _name = "isecure.payment.setup.signer"
    _description = "Payment signer"

    wizard_id = fields.Many2one("isecure.payment.setup", required=True, ondelete="cascade")
    user_id = fields.Many2one("res.users", required=True, string="Signer")
    fingerprint = fields.Char(required=True, string="Public key fingerprint")
    mandatory = fields.Boolean(string="Always required")
