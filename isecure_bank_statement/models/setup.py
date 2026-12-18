# SPDX-License-Identifier: AGPL-3.0-or-later
"""Interactive setup. Credentials must never be fields on an Odoo form or wizard."""

import os
import uuid

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

from ..banks import BANKS as LIVE_BANKS
from . import gateway, vault
from .camt import require
from .connection import BANKS, PROVIDERS

SIM_IBAN = "FI2112345600000785"


class Setup(models.Model):
    _inherit = "isecure.bank.connection"

    managed = fields.Boolean(compute="_compute_managed")

    @api.depends("profile")
    def _compute_managed(self):
        for row in self:
            row.managed = (row.profile or "").startswith(vault.PREFIX)

    @api.model
    def _setup_channels(self):
        channels = {"simulator"}
        if os.getenv("ISECURE_ENABLE_PRODUCTION") == "yes":
            channels.update((*LIVE_BANKS, *PROVIDERS))
            if os.getenv("ISECURE_ENABLE_HOLVI_READ") != "yes":
                channels.discard("holvi")
        if os.getenv("ISECURE_ENABLE_MAVENTA_READ") == "yes":
            channels.add("maventa")
        return channels

    @api.model
    def _setup_manager(self):
        if not self.env.user.has_group("account.group_account_manager"):
            raise AccessError(self.env._("Only accounting administrators can set up access."))
        self.check_access("create")

    @api.model
    def setup_options(self):
        self._setup_manager()
        company = self.env.company
        journals = self.env["account.journal"].search(
            [("company_id", "=", company.id), ("type", "in", ["bank", "purchase", "general"])]
        )
        used = self.search([("company_id", "=", company.id)])
        channels = self._setup_channels()
        return dict(
            company=company.name,
            company_id=company.id,
            today=fields.Date.to_string(fields.Date.context_today(self)),
            channels=[
                dict(
                    id=k,
                    label=v,
                    kind=PROVIDERS.get(k, "bank"),
                    allowed=k in channels,
                    statements=LIVE_BANKS[k].statements if k in LIVE_BANKS else (),
                    payment_format=LIVE_BANKS[k].pain if k in LIVE_BANKS else None,
                    enroll=k not in LIVE_BANKS or LIVE_BANKS[k].certificate,
                )
                for k, v in BANKS
            ],
            journals=[
                dict(
                    id=j.id,
                    name=j.display_name,
                    kind=j.type,
                    iban=j.bank_account_id.sanitized_acc_number if j.type == "bank" else False,
                )
                for j in journals
                if (j.currency_id or company.currency_id).name == "EUR"
                and j.id not in used.journal_id.ids
            ],
            connections=[
                dict(
                    id=r.id,
                    journal=r.journal_id.id,
                    name=r.journal_id.display_name,
                    bank=r.bank,
                    iban=r.iban,
                    start=r.start_date.isoformat(),
                    revision=r._setup_revision(),
                )
                for r in used
                if r.managed
            ],
            can_import_statements=self.env["account.bank.statement"].has_access("create")
            and self.env["account.bank.statement.line"].has_access("create"),
            can_create_bank_account=self.env["res.partner.bank"].has_access("create"),
            simulator_new=self.env["res.partner.bank"].has_access("create")
            and self.env["account.journal"].has_access("create")
            and company.currency_id.name == "EUR"
            and not any(
                j.bank_account_id.sanitized_acc_number == SIM_IBAN
                for j in journals
                if j.type == "bank"
            ),
            practice="practice_seed" in self._fields,
        )

    def _setup_revision(self):
        # Include the last write down to microseconds to reject stale reconnect tabs.
        return self.write_date.isoformat() if self.write_date else ""

    def _setup_check(self, data):
        provider = self.bank if self.bank in PROVIDERS else None
        profile = {"data": data, "providers": [provider] if provider else []}
        with gateway.session(self, profile=profile, provider=provider) as client:
            if provider:
                result = client.check_provider_connection(provider)
                require(
                    isinstance(result, dict)
                    and result.get("ResponseCode") == "00"
                    and result.get("Ready") is True
                    and result.get("Environment") == "production",
                    "The provider is not ready. Check production enrollment, the subscription "
                    "and the Data account for this company.",
                )
            else:
                gateway.references(client, self._statement_kind())

    @api.model
    def _setup_save(self, payload):
        """Called only by the authenticated POST controller, inside a savepoint."""
        self._setup_manager()
        require(
            type(payload) is dict
            and set(payload) - {"statement_type"}
            == {
                "company",
                "bank",
                "journal",
                "iban",
                "start",
                "practice",
                "data",
                "id",
                "revision",
                "consent",
            },
            "Invalid setup request.",
        )
        bank = payload["bank"]
        require(
            payload["consent"] is True
            and payload["company"] == self.env.company.id
            and bank in self._setup_channels(),
            "Check your active company and provider.",
        )
        capability = LIVE_BANKS.get(bank)
        label = payload.get("statement_type")
        if label is not None:
            require(
                not payload["id"] and capability and label in capability.statements,
                "Choose a statement file type from your bank agreement.",
            )
        data = payload["data"]
        require(
            type(data) is dict
            and data.keys() == set(gateway.CREDENTIALS)
            and all(isinstance(v, str) and v.strip() and len(v) <= 1024 for v in data.values())
            and data["api_key"] != "0",
            "Enter a complete Data account.",
        )
        require(
            type(payload["journal"]) is int and type(payload["id"]) is int,
            "Invalid journal or connection.",
        )
        if payload["journal"] == 0 and bank == "simulator" and not payload["id"]:
            require(
                payload["iban"] == SIM_IBAN and self.env.company.currency_id.name == "EUR",
                "Choose a EUR company for the simulator.",
            )
            journal = self.env["account.journal"].create(
                {
                    "name": "Bank Simulator",
                    "type": "bank",
                    "company_id": self.env.company.id,
                    "bank_acc_number": SIM_IBAN,
                }
            )
        else:
            journal = self.env["account.journal"].browse(payload["journal"]).exists()
        journal.check_access("read")
        require(
            journal
            and journal.company_id == self.env.company
            and journal.type == PROVIDERS.get(bank, "bank"),
            "Select the matching journal.",
        )
        iban = journal.bank_account_id.sanitized_acc_number if bank not in PROVIDERS else False
        require(payload["iban"] == iban, "The journal changed. Restart setup.")
        if bank == "simulator":
            require(iban == SIM_IBAN, "Use the dedicated simulator IBAN.")
        elif bank not in PROVIDERS:
            require(iban and iban != SIM_IBAN, "Select a real bank journal.")
        if payload["id"]:
            row = self.browse(payload["id"]).exists()
            row.check_access("write")
            require(
                row
                and row.try_lock_for_update()
                and row.managed
                and row.journal_id == journal
                and row.company_id == self.env.company
                and row.bank == bank
                and row.iban == iban
                and row._setup_revision() == payload["revision"],
                "This connection changed. Reopen setup.",
            )
            row._validate_binding()
        else:
            require(
                not self.search_count([("journal_id", "=", journal.id)]),
                "This journal already has a connection.",
            )
            vals = dict(
                company_id=self.env.company.id,
                journal_id=journal.id,
                bank=bank,
                statement_type=label or (capability.statements[0] if capability else False),
                profile=vault.PREFIX + uuid.uuid4().hex,
                start_date=fields.Date.to_date(payload["start"]),
            )
            if payload["practice"]:
                require(
                    bank == "simulator"
                    and payload["practice"] == "42"
                    and "practice_seed" in self._fields,
                    "Practice data is only available with the simulator add-ons.",
                )
                vals.update(practice_seed="42", start_date=fields.Date.to_date("2026-08-10"))
            row = self.create(vals)
        row._setup_check(data)
        self.env["isecure.data.access"]._replace_access(row, data)
        row.write({"enabled": True, "scheduled": False})
        row.sudo().write({"last_result": False, "last_check": False, "last_date": False})
        row.invalidate_recordset(["profile_status"])
        return row.id

    def action_provider_settings(self):
        """Continue to accounting setup without creating or enabling a source implicitly."""
        self.ensure_one()
        self._setup_manager()
        self.check_access("write")
        if self.bank not in PROVIDERS or not self.enabled or self.company_id != self.env.company:
            raise UserError(self.env._("Choose an enabled provider in your active company."))
        self._validate_binding()
        model = f"isecure.{self.bank}.source"
        if model not in self.env:
            raise UserError(self.env._("Install the matching ISECure provider app first."))
        source = self.env[model].search([("connection_id", "=", self.id)], limit=1)
        source.check_access("write" if source else "create")
        return {
            "type": "ir.actions.act_window",
            "res_model": model,
            "res_id": source.id or False,
            "views": [(False, "form")],
            "context": {"default_connection_id": self.id, "default_journal_id": self.journal_id.id},
        }

    def action_disconnect(self):
        self.ensure_one()
        self._setup_manager()
        self.check_access("write")
        if (
            not self.managed
            or self.company_id != self.env.company
            or not self.try_lock_for_update()
        ):
            raise UserError(self.env._("Reopen the managed connection and try again."))
        self.write({"enabled": False, "scheduled": False})
        self.env["isecure.data.access"].sudo().search([("connection_id", "=", self.id)]).unlink()
        self.invalidate_recordset(["profile_status"])
