# SPDX-License-Identifier: AGPL-3.0-or-later
import json
import re
from collections import Counter
from datetime import date, datetime
from hashlib import sha256

from odoo import Command, fields, models
from odoo.addons.isecure_reconciliation.models.connection import decode, reference
from odoo.exceptions import UserError

TYPES = ["MOBILEPAY_FUNDS_JSON_V1", "MOBILEPAY_FEES_JSON_V1"]


def entries(report):
    pages = report["pages"]
    if not isinstance(pages, list) or not 1 <= len(pages) <= 100:
        raise ValueError
    balance = 0
    identifiers = set()
    cursors = set()
    for pos, page in enumerate(pages):
        more = pos + 1 < len(pages)
        cursor = page.get("cursor")
        if (
            page["tryLater"] is not False
            or page["hasMore"] is not more
            or (more and (not isinstance(cursor, str) or not cursor or cursor in cursors))
            or (not more and cursor is not None)
            or not isinstance(page["items"], list)
        ):
            raise ValueError
        cursors.add(cursor)
        for row in page["items"]:
            psp = row["pspReference"]
            if (
                not isinstance(psp, str)
                or not psp
                or psp in identifiers
                or not isinstance(row["reference"], str)
                or row["ledgerDate"] != report["ledgerDate"]
                or row["currency"] != "EUR"
                or datetime.fromisoformat(row["time"]).tzinfo is None
                or any(
                    type(row[k]) is not int or abs(row[k]) > 999999999999
                    for k in ("amount", "balanceBefore", "balanceAfter")
                )
                or row["balanceBefore"] != balance
            ):
                raise ValueError
            balance += row["amount"]
            if balance != row["balanceAfter"]:
                raise ValueError
            identifiers.add(psp)
            yield row
    if balance:
        raise ValueError


def settlement(funds, fees):
    captured = {}
    refunded = Counter()
    charges = {}
    retained = paid = 0
    payout = ""
    retention_key = ""
    details = []
    for row in entries(funds):
        kind, n, psp, ref = (row[k] for k in ("entryType", "amount", "pspReference", "reference"))
        if payout:
            raise ValueError
        if kind == "capture" and n > 0 and ref:
            captured[psp] = (ref, n)
        elif kind == "refund" and n < 0 and ref:
            refunded[ref] -= n
        elif kind == "fees-retained" and n < 0 and not retained:
            retention_key, retained = psp, -n
        elif kind == "payout-scheduled" and n < 0 and reference(ref):
            payout, paid = reference(ref), -n
        else:
            raise ValueError
        details.append([kind, psp, ref, n])
    offset = 0
    for row in entries(fees):
        kind, n, psp, ref = (row[k] for k in ("entryType", "amount", "pspReference", "reference"))
        if kind == "capture-fee" and n < 0 and psp in captured and captured[psp][0] == ref:
            charges[psp] = -n
        elif kind == "fees-retained" and n > 0 and not offset and psp == retention_key:
            offset = n
        else:
            raise ValueError
        details.append([kind, psp, ref, n])
    gross = sum(n for _, n in captured.values())
    refunds = sum(refunded.values())
    if (
        any(
            n > sum(amount for key, amount in captured.values() if key == ref)
            for ref, n in refunded.items()
        )
        or set(charges) != set(captured)
        or retained != sum(charges.values())
        or retained != offset
        or paid != gross - refunds - retained
        or (details and not payout)
    ):
        raise ValueError
    return gross, refunds, retained, paid, payout, details


class MobilePay(models.Model):
    _name = "isecure.mobilepay.source"
    _inherit = "isecure.provider.source"
    _check_company_auto = True
    _description = "MobilePay daily settlements"
    _provider = "mobilepay"
    _one_connection = models.Constraint(
        "UNIQUE(connection_id)", "Use one MobilePay source per journal."
    )

    ledger_ids_text = fields.Char(
        required=True,
        string="Ledger IDs",
        help="Comma-separated ledger IDs for payouts into this journal.",
    )
    journal_id = fields.Many2one(
        "account.journal",
        required=True,
        check_company=True,
        domain=[("type", "=", "general")],
    )
    clearing_id = fields.Many2one(
        "account.account",
        required=True,
        check_company=True,
        domain=[("account_type", "=", "asset_current"), ("reconcile", "=", True)],
    )
    receipts_id = fields.Many2one(
        "account.account",
        required=True,
        check_company=True,
        domain=[("account_type", "=", "asset_current")],
    )
    fee_id = fields.Many2one(
        "account.account",
        required=True,
        check_company=True,
        domain=[("account_type", "=", "expense")],
    )

    def action_fetch(self):
        self._begin()
        return self.with_context({}, allowed_company_ids=[self.company_id.id])._fetch()

    def _fetch(self):
        if (
            self.journal_id.type != "general"
            or not self.clearing_id.reconcile
            or self.clearing_id == self.receipts_id
            or self.clearing_id.account_type != "asset_current"
            or self.receipts_id.account_type != "asset_current"
            or self.fee_id.account_type != "expense"
            or self.connection_id.journal_id.suspense_account_id
            in (self.clearing_id, self.receipts_id)
        ):
            raise UserError(
                self.env._(
                    "Choose a general journal, distinct clearing accounts and an expense account."
                )
            )
        try:
            self._import_reports(self._downloads(TYPES))
        except (
            ValueError,
            AttributeError,
            TypeError,
            KeyError,
            ArithmeticError,
            RecursionError,
        ):
            raise UserError(
                self.env._(
                    "Incomplete or unsupported MobilePay settlement. Check both daily reports, fees, refunds and payout reference. No entries imported."
                )
            ) from None
        return self._result()

    def _import_reports(self, files):
        allowed = {s.strip() for s in self.ledger_ids_text.split(",")}
        if not all(re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", lid) for lid in allowed):
            raise ValueError
        groups = {}
        for kind, raw in files:
            obj = decode(raw)
            ledger = obj["ledgerId"]
            day = date.fromisoformat(obj["ledgerDate"])
            topic = obj["topic"]
            if (
                type(obj["schemaVersion"]) is not int
                or obj["schemaVersion"] != 1
                or topic not in ("funds", "fees")
                or kind != f"MOBILEPAY_{topic.upper()}_JSON_V1"
            ):
                raise ValueError
            if ledger not in allowed or day < self.connection_id.start_date:
                continue
            group = groups.setdefault((ledger, day), {})
            if topic in group:
                raise ValueError
            group[topic] = (obj, sha256(raw).hexdigest())
        if files and not groups:
            raise UserError(self.env._("No ledger matched the configured IDs and start date."))
        for (ledger, day), group in sorted(groups.items()):
            funds, fhash = group["funds"]
            fees, ehash = group["fees"]
            identity = f"{ledger}/{day}"
            digest = sha256((fhash + ehash).encode()).hexdigest()
            if self._seen(identity, digest):
                continue
            gross, refunds, retained, paid, payout, details = settlement(funds, fees)
            move_id = False
            if paid:

                def line(account, label, cents, identity=identity):
                    return Command.create(
                        {
                            "account_id": account.id,
                            "name": f"MobilePay {identity} {label}",
                            "debit": max(0, cents) / 100,
                            "credit": max(0, -cents) / 100,
                        }
                    )

                lines = [
                    line(self.clearing_id, "payout", paid),
                    line(self.receipts_id, "captures", -gross),
                    line(self.fee_id, "fees", retained),
                ]
                if refunds:
                    lines.append(line(self.receipts_id, "refunds", refunds))
                move = self.env["account.move"].create(
                    {
                        "journal_id": self.journal_id.id,
                        "date": day,
                        "move_type": "entry",
                        "ref": payout,
                        "line_ids": lines,
                    }
                )
                if move.date != day or move.currency_id.name != "EUR" or move.state != "draft":
                    raise ValueError
                move_id = move.id
            self._remember(
                identity=identity,
                digest=digest,
                date=day,
                amount=paid / 100,
                payment_ref=payout or False,
                account_id=self.clearing_id.id,
                move_id=move_id,
                summary=json.dumps(details, ensure_ascii=False),
            )


class Connection(models.Model):
    _inherit = "isecure.bank.connection"

    def _automatic_providers(self):
        providers = super()._automatic_providers()
        if self.env["isecure.mobilepay.source"].search_count(
            [
                ("connection_id", "=", self.id),
                ("enabled", "=", True),
                ("auto_match", "=", True),
            ]
        ):
            providers.add("mobilepay")
        return providers
