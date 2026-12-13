# SPDX-License-Identifier: AGPL-3.0-or-later

from odoo import api, fields, models
from odoo.addons.isecure_bank_statement.models.camt import Hold
from odoo.exceptions import UserError

from . import sepa


class Approval(models.TransientModel):
    _name = "isecure.payment.approval"
    _description = "Approve signed payment"

    payment_id = fields.Many2one("isecure.payment", required=True)
    bank = fields.Selection(related="payment_id.bank")
    amount = fields.Float(related="payment_id.amount")
    digest = fields.Char(related="payment_id.digest")
    signature = fields.Text(required=True)

    @api.constrains("signature")
    def _check_signature(self):
        for rec in self:
            try:
                sepa.signatures(rec.signature)
            except Hold as exc:
                raise UserError(str(exc)) from None

    def action_approve(self):
        self.ensure_one()
        self.check_access("read")
        self.payment_id._approve(self.signature)
        action = self.payment_id._open()
        self.unlink()
        return action
