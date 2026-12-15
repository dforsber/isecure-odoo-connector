# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bind merchant access to one enrolled company, sales unit and service mode."""

import hashlib
import json
import re

from cryptography.fernet import InvalidToken
from odoo import fields, models
from odoo.exceptions import UserError
from odoo.addons.isecure_bank_statement.models import vault

from . import epayment


class Access(models.Model):
    _inherit = "isecure.data.access"

    wallet_ciphertext = fields.Text(copy=False)

    def _replace_access(self, connection, data):
        result = super()._replace_access(connection, data)
        self.sudo().search([("connection_id", "=", connection.id)]).write(
            {"wallet_ciphertext": False}
        )
        return result


class Merchant(models.Model):
    _inherit = "isecure.mobilepay.source"

    def _wallet_row(self):
        self.ensure_one()
        self.check_access("write")
        conn = self.connection_id
        if not (
            self.company_id == self.env.company
            and conn.company_id == self.company_id
            and conn.bank == "mobilepay"
            and conn.managed
            and conn.enabled
            and self.links_enabled
            and self.enabled
            and self.env.user.has_group("account.group_account_manager")
        ):
            raise ValueError
        row = (
            self.env["isecure.data.access"]
            .sudo()
            .search([("connection_id", "=", conn.id)])
        )
        row.ensure_one()
        return row

    def _wallet_binding(self, row):
        return dict(
            database=self.env.cr.dbname,
            company=self.company_id.id,
            source=self.id,
            connection=self.connection_id.id,
            msn=self.merchant_serial,
            mode=self.link_mode,
            account=hashlib.sha256(row.ciphertext.encode()).hexdigest(),
        )

    def _revision(self, row):
        return hashlib.sha256(
            json.dumps(
                [self._wallet_binding(row), row.wallet_ciphertext], sort_keys=True
            ).encode()
        ).hexdigest()

    def action_merchant_settings(self):
        try:
            row = self._wallet_row()
            epayment.check_mode(
                self.env.cr.dbname, self.merchant_serial, self.link_mode
            )
        except ValueError:
            raise UserError(
                self.env._(
                    "Enable the dedicated MobilePay connection and invoice links. Check the sales unit number and ask your host to enable this test or live environment."
                )
            ) from None
        return dict(
            type="ir.actions.client",
            tag="isecure.merchant",
            target="new",
            name=self.env._("Merchant access"),
            params=dict(
                id=self.id,
                company=self.company_id.name,
                mode=self.link_mode,
                msn=self.merchant_serial,
                revision=self._revision(row),
                saved=bool(row.wallet_ciphertext),
            ),
        )

    def _save_merchant(self, data):
        self.ensure_one()
        self.check_access("write")
        self.connection_id._acquire()
        self.lock_for_update()
        row = self._wallet_row()
        if data.get("revision") != self._revision(row):
            raise ValueError
        if data.get("remove") is True:
            if (
                self.env["isecure.mobilepay.link"]
                .sudo()
                .search_count(
                    [
                        ("source_id", "=", self.id),
                        ("state", "not in", ["cancelled", "expired", "refunded"]),
                    ],
                    limit=1,
                )
            ):
                raise ValueError
            row.write({"wallet_ciphertext": False})
            return
        epayment.check_mode(self.env.cr.dbname, self.merchant_serial, self.link_mode)
        config = {}
        for key in ("client_id", "client_secret", "subscription_key"):
            if not isinstance(data.get(key), str) or not re.fullmatch(
                r"[!-~]{1,2048}", data[key]
            ):
                raise ValueError
            config[key] = data[key]
        origin = (
            self.env["ir.config_parameter"]
            .sudo()
            .get_param("web.base.url", "")
            .rstrip("/")
        )
        if not re.fullmatch(r"https://[a-zA-Z0-9.-]+", origin):
            raise ValueError
        config["return_origin"] = origin
        epayment.check_access(config, self.link_mode, self.merchant_serial)
        payload = dict(binding=self._wallet_binding(row), config=config)
        row.write(
            {
                "wallet_ciphertext": vault._cipher()
                .encrypt(json.dumps(payload).encode())
                .decode()
            }
        )

    def _wallet_profile(self):
        if not self.connection_id.managed:
            return epayment.profile(
                self.env.cr.dbname,
                self.company_id.id,
                self.merchant_serial,
                self.link_mode,
            )
        row = self._wallet_row()
        epayment.check_mode(self.env.cr.dbname, self.merchant_serial, self.link_mode)
        try:
            payload = json.loads(
                vault._cipher().decrypt((row.wallet_ciphertext or "").encode())
            )
            if payload["binding"] != self._wallet_binding(row):
                raise ValueError
            return payload["config"]
        except (InvalidToken, KeyError):
            raise ValueError from None
