# SPDX-License-Identifier: AGPL-3.0-or-later
import json
import re
from collections import defaultdict
from decimal import Decimal

from odoo import api, fields, models
from odoo.addons.isecure_bank_statement.models import camt, gateway
from odoo.addons.isecure_bank_statement.models.camt import Hold
from odoo.exceptions import AccessError, UserError, ValidationError

from .practice import unpack

SEEDS = ["0", "1", "11", "42", "100", "101", "755", "2026", "32768", "65535"]


def reference(value):
    """Match Finnish domestic and ISO 11649 references, preserving leading zeros."""
    if not isinstance(value, str):
        return ""
    text = value.replace(" ", "").upper()
    if re.fullmatch(r"[0-9]{4,20}", text) and int(text):
        check = sum(int(n) * (7, 3, 1)[i % 3] for i, n in enumerate(text[-2::-1]))
        return text if (check + int(text[-1])) % 10 == 0 else ""
    if re.fullmatch(r"RF[0-9]{2}[0-9A-Z]{1,21}", text):
        digits = "".join(str(int(c, 36)) for c in text[4:] + text[:4])
        return text if int(digits) % 97 == 1 else ""
    return ""


def money(value):
    if (
        type(value) not in (int, Decimal)
        or not Decimal(value).is_finite()
        or abs(value) > 9999999999
    ):
        raise ValueError
    cents = Decimal(value) * 100
    if cents != int(cents):
        raise ValueError
    return int(cents)


def _unique(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def decode(raw):
    if not 0 < len(raw) <= 8 * 1024 * 1024:
        raise ValueError
    result = json.loads(
        raw.decode("utf-8"),
        object_pairs_hook=_unique,
        parse_float=Decimal,
        parse_constant=lambda x: (_ for _ in ()).throw(ValueError()),
    )
    if not isinstance(result, dict):
        raise TypeError
    return result


class Entry(models.Model):
    _name = "isecure.provider.entry"
    _description = "ISECure provider document"
    _check_company_auto = True
    _rec_name = "identity"
    _order = "date desc, id desc"

    connection_id = fields.Many2one("isecure.bank.connection", required=True, ondelete="restrict")
    company_id = fields.Many2one(related="connection_id.company_id", store=True, index=True)
    provider = fields.Char(required=True)
    identity = fields.Char(required=True)
    digest = fields.Char(required=True)
    date = fields.Date(required=True)
    payment_ref = fields.Char(index=True)
    amount = fields.Monetary(currency_field="currency_id", required=True)
    currency_id = fields.Many2one(related="company_id.currency_id")
    move_id = fields.Many2one("account.move", check_company=True, ondelete="restrict")
    account_id = fields.Many2one("account.account", check_company=True, ondelete="restrict")
    partner_id = fields.Many2one("res.partner", check_company=True, ondelete="restrict")
    summary = fields.Text()
    _unique_document = models.Constraint(
        "UNIQUE(company_id,provider,identity)",
        "This provider document is already recorded.",
    )


class Source(models.AbstractModel):
    _name = "isecure.provider.source"
    _description = "ISECure provider import configuration"
    _check_company_auto = True
    _rec_name = "connection_id"

    connection_id = fields.Many2one("isecure.bank.connection", required=True, ondelete="restrict")
    company_id = fields.Many2one(related="connection_id.company_id", store=True, index=True)
    enabled = fields.Boolean(default=False)
    auto_match = fields.Boolean(string="Automatically reconcile exact matches", default=False)

    def write(self, vals):
        if "connection_id" in vals:
            raise AccessError(self.env._("The connection cannot be replaced."))
        return super().write(vals)

    def _begin(self):
        self.ensure_one()
        self.check_access("write")
        self.connection_id._acquire()
        self.lock_for_update()
        if (
            not self.enabled
            or self.company_id != self.env.company
            or self.company_id.currency_id.name != "EUR"
        ):
            raise UserError(self.env._("Enable this source in the active EUR company."))
        if self.connection_id.bank == "simulator" and not self.connection_id.practice_seed:
            raise UserError(
                self.env._("Select a practice dataset when creating the simulator connection.")
            )

    def _downloads(self, types):
        conn = self.connection_id
        files = []
        size = 0
        try:
            with gateway.session(conn, provider=self._provider) as client:
                if conn.practice_seed:
                    # Use one authenticated download per practice action, keeping the live flow separate.
                    if conn.bank != "simulator":
                        raise UserError(self.env._("Practice imports require the simulator."))
                    wire = f"SIM{conn.practice_seed}PACK"
                    try:
                        (ref,) = gateway.references(client, wire)
                        raw = client.download_file_bytes(wire, ref)
                        if len(raw) > 1_048_576:
                            raise ValueError
                        return unpack(decode(raw), conn.practice_seed, self._provider)
                    except (KeyError, ValueError, TypeError, RecursionError, ArithmeticError):
                        raise UserError(
                            self.env._("Incomplete or changed practice dataset. No files imported.")
                        ) from None
                for wire in types:
                    refs = gateway.references(client, wire)
                    if len(refs) > 1000:
                        raise ValueError
                    for ref in refs:
                        raw = client.download_file_bytes(wire, ref)
                        size += len(raw)
                        if size > 32 * 1024 * 1024:
                            raise ValueError
                        files.append((wire, raw))
        except Hold as exc:
            raise UserError(str(exc)) from None
        except ValueError:
            raise UserError(self.env._("Provider batch exceeds the supported size.")) from None
        return files

    def _seen(self, identity, digest):
        existing = self.env["isecure.provider.entry"].search(
            [
                ("provider", "=", self._provider),
                ("company_id", "=", self.company_id.id),
                ("identity", "=", identity),
            ],
            limit=1,
        )
        if existing and (existing.connection_id != self.connection_id or existing.digest != digest):
            raise UserError(
                self.env._(
                    "A provider record changed or belongs to another journal. Review it before retrying."
                )
            )
        return bool(existing)

    def _remember(self, **values):
        # Only the immutable import receipt needs elevated rights. Moves use the accountant's rights.
        self.env["isecure.provider.entry"].with_context(
            {}, allowed_company_ids=[self.company_id.id]
        ).sudo().create(
            {
                "provider": self._provider,
                "connection_id": self.connection_id.id,
                **values,
            }
        )

    def _result(self):
        action = self.env["ir.actions.act_window"]._for_xml_id(
            "isecure_reconciliation.entries_action"
        )
        action["domain"] = [
            ("connection_id", "=", self.connection_id.id),
            ("provider", "=", self._provider),
        ]
        return action


class Connection(models.Model):
    _inherit = "isecure.bank.connection"

    practice_seed = fields.Selection([(i, i) for i in SEEDS], copy=False, string="Practice dataset")

    @api.constrains("bank", "practice_seed")
    def _check_practice(self):
        if any(c.practice_seed and c.bank != "simulator" for c in self):
            raise ValidationError(self.env._("Practice datasets require the Bank Simulator."))

    def write(self, vals):
        if "practice_seed" in vals:
            raise AccessError(self.env._("A saved dataset cannot be replaced."))
        return super().write(vals)

    def _statement_kind(self):
        return f"SIM{self.practice_seed}CAMT" if self.practice_seed else super()._statement_kind()

    def _automatic_providers(self):
        return set()

    def action_match_providers(self):
        self._acquire()
        return self._match_providers({"maventa", "mobilepay"})

    def _match_providers(self, providers):
        self.ensure_one()
        if not providers:
            return False
        if self.company_id != self.env.company:
            raise UserError(self.env._("Switch to the journal company before reconciling."))
        rows = defaultdict(list)
        for receipt in self.env["isecure.provider.entry"].search(
            [("connection_id", "=", self.id), ("payment_ref", "!=", False)]
        ):
            rows[receipt.payment_ref].append(receipt)
        lines = defaultdict(list)
        eligible = self.file_ids.filtered(
            lambda f: f.state == "imported" and not f.conflict_digest and f.posted_identity
        ).statement_id
        for line in self.file_ids.statement_id.line_ids:
            if line.isecure_creditor_ref:
                lines[line.isecure_creditor_ref].append(line)
        count = 0
        for key, items in lines.items():
            if len(items) != 1 or len(rows[key]) != 1:
                continue
            entry = rows[key][0]
            line = items[0]
            if entry.provider not in providers or line.is_reconciled or line.statement_id not in eligible:
                continue
            move = entry.move_id
            if (
                not move
                or move.state != "posted"
                or move.company_id != self.company_id
                or move.currency_id.name != "EUR"
                or line.journal_id != self.journal_id
                or line.currency_id.name != "EUR"
                or line.foreign_currency_id
                or line.amount != entry.amount
                or line.date < entry.date
                or move.date > line.date
                or move.date < entry.date
                or line.state != "posted"
            ):
                continue
            if entry.provider == "maventa" and (
                move.move_type != "in_invoice"
                or move.partner_id != entry.partner_id
                or move.ref != entry.summary
                or move.invoice_date != entry.date
                or reference(move.payment_reference) != key
                or move.amount_total != -entry.amount
            ):
                continue
            if entry.provider == "mobilepay" and (
                move.move_type != "entry" or reference(move.ref) != key
            ):
                continue
            candidates = move.line_ids.filtered(
                lambda l, account=entry.account_id: l.account_id == account and not l.reconciled
            )
            if (
                len(candidates) != 1
                or candidates.amount_residual != line.amount
                or candidates.balance != line.amount
            ):
                continue
            if (
                line.partner_id
                and line.partner_id.commercial_partner_id != entry.partner_id.commercial_partner_id
            ):
                continue
            if not line.try_lock_for_update() or not candidates.try_lock_for_update():
                continue
            # Respect existing OCA proposals and require a single full settlement, never a write-off.
            with self.env.cr.savepoint():
                if sorted(v["kind"] for v in line.reconcile_data_info["data"]) != [
                    "liquidity",
                    "suspense",
                ]:
                    continue
                line._add_account_move_line(candidates)
                if not line.can_reconcile:
                    raise UserError(
                        self.env._("OCA could not create an exact match. Review the booking.")
                    )
                line.reconcile_bank_line()
                if not line.is_reconciled or not candidates.reconciled:
                    raise UserError(self.env._("Incomplete reconciliation was rolled back."))
            count += 1
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "message": self.env._("%s exact matches reconciled.", count),
                "type": "success",
            },
        }


class StatementLine(models.Model):
    _inherit = "account.bank.statement.line"
    isecure_creditor_ref = fields.Char(copy=False, readonly=True, index=True)

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        if not self.env.su and any(lines.mapped("isecure_creditor_ref")):
            raise AccessError(self.env._("Only the statement importer records bank references."))
        return lines

    def write(self, vals):
        if "isecure_creditor_ref" in vals and not self.env.su:
            raise AccessError(self.env._("Only the statement importer records bank references."))
        return super().write(vals)


class Delivery(models.Model):
    _inherit = "isecure.bank.file"

    def _after_statement_import(self, info, keys, statement):
        super()._after_statement_import(info, keys, statement)
        bank_lines = {line.unique_import_id: line for line in statement.line_ids}
        for key, node in zip(keys, info.node.findall(f"{{{camt.NS}}}Ntry"), strict=True):
            transactions = node.findall("./{*}NtryDtls/{*}TxDtls")
            if len(transactions) != 1:
                continue
            refs = transactions[0].findall("./{*}RmtInf/{*}Strd/{*}CdtrRefInf/{*}Ref")
            parsed = reference(refs[0].text) if len(refs) == 1 else ""
            if parsed:
                bank_lines[key].sudo().write({"isecure_creditor_ref": parsed})
        self.connection_id._match_providers(self.connection_id._automatic_providers())
