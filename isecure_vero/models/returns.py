# SPDX-License-Identifier: AGPL-3.0-or-later
import json
import re
from collections import Counter
from hashlib import sha256

from dateutil.relativedelta import relativedelta
from odoo import api, fields, models
from odoo.exceptions import UserError

from . import vero

ERRORS = (ValueError, TypeError, KeyError, AttributeError, OSError, OverflowError)
FREQUENCIES = [("VATMON", "Monthly"), ("VATQTR", "Quarterly"), ("VATANN", "Annual")]


def after_commit(registry, uid, company, record):
    # Commit the one-shot claim before filing. A lost response only allows lookup.
    context = {"allowed_company_ids": [company]}
    with registry.cursor() as cr:
        if (
            not api.Environment(cr, uid, context)["isecure.vero.return"]
            .browse(record)
            ._claim()
        ):
            return
    with registry.cursor() as cr:
        api.Environment(cr, uid, context)["isecure.vero.return"].browse(record)._send()


def snapshot(env, start, end, frequency, no_activity, reason):
    company = env.company
    bid = company.company_registry
    if (
        company.currency_id.name != "EUR"
        or company.account_fiscal_country_id.code != "FI"
        or company.chart_template != "fi"
        or not re.fullmatch(r"[0-9]{7}-[0-9]", bid or "")
    ):
        raise UserError(
            env._(
                "Use a synthetic Finnish EUR company with the Finnish chart and a test Business ID."
            )
        )
    domain = [
        ("company_id", "=", company.id),
        ("date", ">=", start),
        ("date", "<=", end),
    ]
    if env["account.move"].search_count(domain + [("state", "=", "draft")], limit=1):
        raise UserError(env._("Review outstanding drafts for this period."))
    lines = (
        env["account.move.line"]
        .with_context(lang="en_US")
        .search(
            domain
            + [
                ("parent_state", "=", "posted"),
                "|",
                "|",
                ("tax_tag_ids", "!=", False),
                ("tax_line_id", "!=", False),
                ("tax_ids", "!=", False),
            ],
            order="id",
        )
    )
    if no_activity and lines:
        raise UserError(env._("There are tax entries for this period."))
    amounts = Counter()
    evidence = []
    covered = set()
    used = set()
    for line in lines:
        tags = line.tax_tag_ids
        if any(
            tag.country_id.code != "FI" or tag.name not in vero.TAGS for tag in tags
        ):
            raise UserError(
                env._("Review unsupported or foreign VAT tags before filing.")
            )
        if line.tax_line_id:
            used.add((line.move_id.id, line.tax_line_id.id))
            if tags:
                covered.add((line.move_id.id, line.tax_line_id.id))
        for tax in line.tax_ids:
            used.add((line.move_id.id, tax.id))
            if tags and not tax.amount:
                covered.add((line.move_id.id, tax.id))
        value = round(line.balance * 100)
        for tag in tags:
            amounts[tag.name] += value
        evidence.append(
            (
                line.id,
                value,
                sorted(tags.ids),
                line.tax_line_id.id,
                sorted(line.tax_ids.ids),
            )
        )
    if used - covered or (not amounts and not no_activity):
        raise UserError(
            env._(
                "Check unmapped taxes or explicitly confirm no activity for an empty period."
            )
        )
    try:
        values, net = vero.details(amounts)
    except ValueError:
        raise UserError(
            env._("Check the taxable base for each purchase and import.")
        ) from None
    data = {
        "BusinessId": bid,
        "FilingPeriod": end.isoformat(),
        "ReplacementReturn": bool(reason),
        "NoActivity": no_activity,
        "ContactDetails": {
            "FullName": "Synthetic Test",
            "PhoneNumber": "+358000000000",
        },
    }
    if not no_activity:
        data["VATDetails"] = values
    if reason:
        data["ReplacementReason"] = reason
    body = json.dumps(data, sort_keys=True, indent=2)
    digest = sha256(
        json.dumps([company.id, start.isoformat(), frequency, body, evidence]).encode()
    ).hexdigest()
    return dict(business_id=bid, payload=body, digest=digest, net=net / 100)


class Prepare(models.TransientModel):
    _name = "isecure.vero.prepare"
    _description = "Prepare a test VAT return"
    period_end = fields.Date(required=True)
    frequency = fields.Selection(FREQUENCIES, required=True, default="VATMON")
    no_activity = fields.Boolean()
    previous_id = fields.Many2one("isecure.vero.return")
    reason = fields.Selection(vero.REASONS)

    def action_prepare(self):
        self.ensure_one()
        self = self.with_context({}, allowed_company_ids=[self.env.company.id])
        self.check_access("write")
        company = self.env.company
        company.lock_for_update()
        end = self.period_end
        months = {"VATMON": 1, "VATQTR": 3, "VATANN": 12}[self.frequency]
        if (
            end.year < 2025
            or end.year > 2090
            or end.month % months
            or end != end + relativedelta(day=31)
        ):
            raise UserError(
                self.env._(
                    "Choose the last day of a month, calendar quarter or year from 2025 onwards."
                )
            )
        start = end + relativedelta(day=1, months=1 - months)
        returns = self.env["isecure.vero.return"]
        prior = returns.search(
            [
                ("company_id", "=", company.id),
                ("period_start", "<=", end),
                ("period_end", ">=", start),
                ("state", "not in", ["discarded", "rejected"]),
            ],
            order="id desc",
            limit=1,
        )
        if (
            prior != self.previous_id
            or bool(prior) != bool(self.reason)
            or (
                prior
                and (
                    prior.state != "verified"
                    or prior.period_start != start
                    or prior.period_end != end
                    or prior.business_id != company.company_registry
                )
            )
        ):
            raise UserError(
                self.env._(
                    "Check overlapping returns. Correct only the latest verified return and choose a reason."
                )
            )
        vals = snapshot(
            self.env, start, end, self.frequency, self.no_activity, self.reason
        )
        if prior and json.loads(prior.payload).get("VATDetails") == json.loads(
            vals["payload"]
        ).get("VATDetails"):
            raise UserError(self.env._("The return figures have not changed."))
        report = returns.sudo().create(
            dict(
                vals,
                company_id=company.id,
                period_start=start,
                period_end=end,
                frequency=self.frequency,
                previous_id=prior.id,
                reason=self.reason,
                no_activity=self.no_activity,
                prepared_by=self.env.uid,
            )
        )
        return {
            "type": "ir.actions.act_window",
            "res_model": returns._name,
            "res_id": report.id,
            "view_mode": "form",
            "name": self.env._("Review test VAT"),
        }


class Return(models.Model):
    _name = "isecure.vero.return"
    _description = "Vero test VAT return"
    _order = "id desc"
    _rec_name = "period_end"
    _one_revision = models.UniqueIndex(
        "(company_id,period_end,COALESCE(previous_id,0)) WHERE state NOT IN ('discarded','rejected')",
        "This version already exists.",
    )
    _one_receipt = models.Constraint(
        "UNIQUE(receipt_id)", "This receipt already belongs to a return."
    )
    company_id = fields.Many2one("res.company", required=True, ondelete="restrict")
    business_id = fields.Char(required=True)
    period_start = fields.Date(required=True)
    period_end = fields.Date(required=True)
    frequency = fields.Selection(FREQUENCIES, required=True)
    no_activity = fields.Boolean()
    previous_id = fields.Many2one("isecure.vero.return", ondelete="restrict")
    reason = fields.Selection(vero.REASONS)
    payload = fields.Text(required=True)
    digest = fields.Char(required=True)
    net = fields.Float(digits=(16, 2), string="Payable (+) or refund (−), EUR")
    prepared_by = fields.Many2one("res.users", required=True)
    approved_by = fields.Many2one("res.users")
    approved_at = fields.Datetime()
    receipt_id = fields.Char()
    accepted_at = fields.Char()
    checked_at = fields.Datetime()
    issue = fields.Char()
    state = fields.Selection(
        [
            (v, v.title())
            for v in (
                "review",
                "approved",
                "queued",
                "unknown",
                "received",
                "verified",
                "rejected",
                "discarded",
            )
        ],
        required=True,
        default="review",
    )

    def _guard(self, *states):
        self.ensure_one()
        self = self.with_context({}, allowed_company_ids=[self.env.company.id])
        self.check_access("read")
        self.lock_for_update()
        if self.company_id != self.env.company or (states and self.state not in states):
            raise UserError(
                self.env._("Check the current company and refresh the return.")
            )
        return self

    def _validate(self):
        vals = snapshot(
            self.env,
            self.period_start,
            self.period_end,
            self.frequency,
            self.no_activity,
            self.reason,
        )
        if (
            vals["digest"] != self.digest
            or vals["payload"] != self.payload
            or vals["net"] != self.net
        ):
            raise UserError(
                self.env._("Books changed. Discard and prepare a fresh return.")
            )

    def _config(self):
        if self.company_id.company_registry != self.business_id:
            raise ValueError
        return vero.profile(self.env.cr.dbname, self.company_id.id, self.business_id)

    def action_approve(self):
        self = self._guard("review")
        self._validate()
        self.sudo().write(
            {
                "state": "approved",
                "approved_at": fields.Datetime.now(),
                "approved_by": self.env.uid,
            }
        )
        return True

    def action_discard(self):
        self = self._guard("review", "approved", "queued")
        self.sudo().write({"state": "discarded"})
        return True

    def action_correct(self):
        self = self._guard("verified")
        return {
            "type": "ir.actions.act_window",
            "res_model": "isecure.vero.prepare",
            "target": "new",
            "view_mode": "form",
            "context": {
                "default_period_end": self.period_end,
                "default_frequency": self.frequency,
                "default_previous_id": self.id,
            },
        }

    def action_submit(self):
        self = self._guard("approved", "queued")
        self._validate()
        try:
            self._config()
        except ERRORS:
            raise UserError(
                self.env._(
                    "Configure the synthetic test company and certificate on the server."
                )
            ) from None
        self.sudo().write({"state": "queued", "issue": False})
        args = (self.env.registry, self.env.uid, self.company_id.id, self.id)
        self.env.cr.postcommit.add(lambda: after_commit(*args))
        return True

    def _claim(self):
        self = self._guard()
        if self.state != "queued":
            return False
        self.sudo().write(
            {
                "state": "unknown",
                "issue": self.env._(
                    "Filing unconfirmed. Check the filed return before any further action."
                ),
            }
        )
        return True

    def _send(self):
        self = self._guard("unknown")
        payload = json.loads(self.payload)
        try:
            self._validate()
            config = self._config()
            periods = vero.request(
                config,
                vero.PERIODS,
                {"BusinessId": self.business_id, "FilingYear": self.period_end.year},
            )
            imports = (
                payload.get("VATDetails", {})
                .get(vero.BASES, {})
                .get("ImportsOfGoodsFromOutsideEU", 0)
            )
            if not vero.matches_period(
                periods,
                self.period_start.isoformat(),
                self.period_end.isoformat(),
                self.frequency,
                bool(self.previous_id),
                imports,
            ):
                raise ValueError
            if self.previous_id:
                previous = vero.request(config, vero.LOOKUP, self._query())
                if not vero.matches_filed(
                    previous, json.loads(self.previous_id.payload), self.previous_id.net
                ):
                    raise ValueError
        except (*ERRORS, UserError):
            self.sudo().write(
                {
                    "state": "review",
                    "approved_at": False,
                    "approved_by": False,
                    "issue": self.env._(
                        "Nothing filed. Check the books, certificate, period, prior filing and customs figures before approval."
                    ),
                }
            )
            return
        try:
            key, stamp = vero.receipt(vero.request(config, vero.FILE, payload))
        except vero.Rejected as exc:
            self.sudo().write(
                {
                    "state": "rejected",
                    "issue": self.env._(
                        "Vero rejected this submission (code %s). Prepare a new version.",
                        str(exc),
                    ),
                }
            )
            return
        except ERRORS:
            return
        self.sudo().write(
            {
                "state": "received",
                "receipt_id": key,
                "accepted_at": stamp,
                "issue": False,
            }
        )

    def _query(self):
        return {
            "BusinessId": self.business_id,
            "FilingPeriod": self.period_end.isoformat(),
        }

    def action_verify(self):
        self = self._guard("received", "unknown")
        try:
            filed = vero.request(self._config(), vero.LOOKUP, self._query())
            matched = vero.matches_filed(filed, json.loads(self.payload), self.net)
        except ERRORS:
            matched = False
        values = {
            "checked_at": fields.Datetime.now(),
            "issue": self.env._(
                "Pending, unavailable or different amounts. Verify with Vero. Do not resubmit."
            ),
        }
        if matched and self.receipt_id:
            values.update(state="verified", issue=False)
        elif matched:
            values.update(
                issue=self.env._(
                    "Filed figures match but the original receipt is missing. Confirm with Vero."
                )
            )
        self.sudo().write(values)
        return True
