# SPDX-License-Identifier: AGPL-3.0-or-later
from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from stdnum import iban as iban_check

from ..banks import BANKS as LIVE_BANKS
from . import gateway
from .camt import KIND, Hold

PROVIDERS = {"maventa": "purchase", "mobilepay": "general"}
BANKS = [
    ("maventa", "Maventa · invoices"),
    ("mobilepay", "Vipps MobilePay · settlements"),
    ("simulator", "Bank Simulator · gpgtest"),
    *((code, bank.label + " · production") for code, bank in LIVE_BANKS.items()),
]


class Connection(models.Model):
    _name = "isecure.bank.connection"
    _description = "ISECure bank connection"
    _check_company_auto = True
    _rec_name = "journal_id"

    def _load_data_profile(self):
        """Private server hook. All providers go through the same binding checks."""
        self.ensure_one()
        return gateway.file_profile(self.profile)

    def _get_http_session(self):
        """Optional per-operation Requests session. The gateway closes it after logout."""
        self.ensure_one()
        return None

    company_id = fields.Many2one(
        "res.company", required=True, default=lambda self: self.env.company
    )
    journal_id = fields.Many2one(
        "account.journal", required=True, ondelete="restrict", check_company=True
    )
    bank = fields.Selection(BANKS, default="simulator", required=True)
    statement_type = fields.Char(string="Statement file type", readonly=True, copy=False)
    profile = fields.Char(
        required=True, help="Name of the server-side profile. Never enter a credential here."
    )
    iban = fields.Char(
        string="IBAN",
        readonly=True,
        help="Copied from the selected journal when saved. Change the account on the journal first.",
    )
    profile_status = fields.Selection(
        [
            ("invalid", "Invalid profile name"),
            ("missing", "No matching Data profile"),
            ("matched", "Data profile matched"),
        ],
        compute="_compute_profile_status",
    )
    start_date = fields.Date(
        required=True, help="First permitted booking date after switching importers."
    )
    enabled = fields.Boolean(string="Allow access to ISECure", default=False)
    scheduled = fields.Boolean(string="Check automatically", default=False)
    scheduled_at = fields.Datetime(readonly=True, copy=False, string="Last scheduled attempt")
    last_check = fields.Datetime(readonly=True, string="Last successful check")
    last_result = fields.Char(readonly=True)
    last_date = fields.Date(readonly=True, string="Latest statement")
    file_ids = fields.One2many("isecure.bank.file", "connection_id", readonly=True)

    _one_journal = models.Constraint(
        "UNIQUE(journal_id)", "This journal already has an ISECure connection."
    )
    _one_account = models.Constraint(
        "UNIQUE(company_id, iban)", "This account already has an ISECure connection."
    )
    _one_profile = models.Constraint(
        "UNIQUE(profile)", "A profile can only belong to one connection."
    )

    @api.onchange("journal_id")
    def _onchange_journal_id(self):
        # Preview only. create() independently takes the saved snapshot from the journal.
        self.iban = self.journal_id.bank_account_id.sanitized_acc_number

    @api.depends("profile", "journal_id", "company_id", "bank", "iban")
    def _compute_profile_status(self):
        """Check the local binding only. Do not start a session or expose profile contents."""
        for conn in self:
            conn.profile_status = False
            if (
                not conn.profile
                or not conn.bank
                or not conn.journal_id
                or (not conn.iban and conn.bank not in PROVIDERS)
            ):
                continue
            if not gateway.PROFILE.fullmatch(conn.profile):
                conn.profile_status = "invalid"
                continue
            if (
                conn.company_id not in self.env.companies
                or conn.journal_id.company_id != conn.company_id
                or (
                    conn.bank not in PROVIDERS
                    and conn.journal_id.bank_account_id.sanitized_acc_number != conn.iban
                )
            ):
                continue
            try:
                gateway.read_profile(conn)
            except Hold:
                conn.profile_status = "missing"
            else:
                conn.profile_status = "matched"

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            journal = self.env["account.journal"].browse(vals["journal_id"])
            journal.check_access("read")
            bank = LIVE_BANKS.get(vals.get("bank"))
            label = vals.get("statement_type")
            if label and (not bank or label not in bank.statements):
                raise ValidationError(self.env._("Choose a supported file type for this bank."))
            if vals.get("bank") in PROVIDERS:
                vals.update(iban=False, last_result=False, last_check=False, last_date=False)
                continue
            current = journal.bank_account_id.sanitized_acc_number
            if vals.get("iban") and vals["iban"] != current:
                raise ValidationError(
                    self.env._("The journal IBAN changed. Select the journal again before saving.")
                )
            vals["iban"] = current
            if not vals["iban"]:
                raise ValidationError(
                    self.env._("Set the journal's bank account before connecting.")
                )
            vals.update(last_result=False, last_check=False, last_date=False)
        return super().create(vals_list)

    def write(self, vals):
        if set(vals).intersection(
            {"profile", "journal_id", "bank", "company_id", "iban", "start_date", "statement_type"}
        ) or (not self.env.su and set(vals) - {"enabled", "scheduled"}):
            raise AccessError(self.env._("Saved journal and profile bindings are immutable."))
        return super().write(vals)

    @api.constrains("company_id", "journal_id", "iban", "enabled", "scheduled", "profile")
    def _validate_binding(self):
        for conn in self:
            journal = conn.journal_id
            if not gateway.PROFILE.fullmatch(conn.profile):
                raise ValidationError(
                    self.env._("Use a server profile name with lowercase letters, digits, _ or -.")
                )
            journal = conn.journal_id
            if conn.bank in PROVIDERS:
                if (
                    journal.company_id != conn.company_id
                    or conn.iban
                    or conn.scheduled
                    or journal.type != PROVIDERS[conn.bank]
                    or (journal.currency_id or conn.company_id.currency_id).name != "EUR"
                ):
                    raise ValidationError(self.env._("Select the EUR journal for this provider."))
                continue
            if not iban_check.is_valid(conn.iban):
                raise ValidationError(self.env._("Provide a valid IBAN on the bank journal."))
            if (
                journal.company_id != conn.company_id
                or journal.type != "bank"
                or journal.bank_account_id.sanitized_acc_number != conn.iban
                or (journal.currency_id or conn.company_id.currency_id).name != "EUR"
            ):
                raise ValidationError(
                    self.env._("Select a matching EUR bank journal belonging to this company.")
                )

    def _acquire(self):
        self.ensure_one()
        self.check_access("write")
        if not self.try_lock_for_update():
            raise UserError(self.env._("A sync or import is already running. Refresh in a moment."))
        if not self.enabled:
            raise UserError(
                self.env._("Connection disabled. Review the disclosure before enabling it.")
            )
        self._validate_binding()

    def _record(self, message, **values):
        # Only connector-owned status fields. No user-provided dictionary is accepted via RPC.
        self.sudo().write({"last_result": message, **values})

    def action_check(self):
        """Queue references only. The transaction finishes before a download can start."""
        self._require_bank()
        self._acquire()
        self._collect(discover=True)

    def _require_bank(self):
        if self.bank in PROVIDERS:
            raise UserError(
                self.env._("Open the invoice or settlement source for this connection.")
            )

    def _statement_kind(self):
        # Existing connections retain their previous listing and queued download keys.
        return self.statement_type or KIND

    def _discover(self, client):
        refs = gateway.references(client, self._statement_kind())
        known = set(
            self.env["isecure.bank.file"]
            .search([("connection_id", "=", self.id), ("reference", "in", refs)])
            .mapped("reference")
        )
        new = [{"connection_id": self.id, "reference": ref} for ref in refs if ref not in known]
        if new:
            self.env["isecure.bank.file"].with_context(
                {}, allowed_company_ids=[self.company_id.id]
            ).sudo().create(new)
        self._record(
            (
                self.env._("%(new)s new, %(total)s available.", new=len(new), total=len(refs))
                if refs
                else self.env._(
                    "No statements available yet. Check again after the bank's next delivery."
                )
            ),
            last_check=fields.Datetime.now(),
        )

    def _pending(self):
        return self.env["isecure.bank.file"].search(
            [("connection_id", "=", self.id), ("state", "=", "pending")],
            order="checked_at asc nulls first, id",
            limit=10,
        )

    def action_download(self):
        self._require_bank()
        self._acquire()
        pending = self._pending()
        if not pending:
            self._record(self.env._("Nothing queued. Check for statements first."))
            return
        self._collect(files=pending)

    def _collect(self, *, discover=False, files=None):
        # At most one Data session per sync. Keep the queue fixed before discovery.
        current = None
        try:
            with gateway.session(self) as client:
                if discover:
                    self._discover(client)
                for delivery in files or ():
                    current = delivery
                    delivery._receive(
                        client.download_file_bytes(self._statement_kind(), delivery.reference)
                    )
                    current = None
        except Hold as exc:
            self._record(str(exc))
            if current:
                current.sudo().write({"issue": str(exc), "checked_at": fields.Datetime.now()})
            return
        if files:
            self._record(self.env._("%s checked. Review the files below.", len(files)))

    @api.model
    def _cron_poll(self):
        # Fetch only previously committed references. A later run downloads new discoveries.
        domain = [
            ("enabled", "=", True),
            ("scheduled", "=", True),
            ("bank", "not in", list(PROVIDERS)),
        ]
        for conn in self.search(domain, order="scheduled_at asc nulls first,id", limit=10):
            if not conn.try_lock_for_update() or not conn.filtered_domain(domain):
                continue
            conn = conn.with_company(conn.company_id)
            try:
                with self.env.cr.savepoint():
                    conn._acquire()
                    conn._collect(discover=True, files=conn._pending())
            except UserError:
                conn._record(
                    self.env._("Scheduled check stopped. Verify the journal and company binding.")
                )
            conn.sudo().write({"scheduled_at": fields.Datetime.now()})
            if self.env.context.get("cron_id") and not self.env["ir.cron"]._commit_progress(1):
                break
