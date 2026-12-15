# SPDX-License-Identifier: AGPL-3.0-or-later
"""One approval, one immutable document and one submission per posted move."""

import base64
import os
from hashlib import sha256
from uuid import UUID, uuid4

from isecure_client import ISECureClient
from odoo import api, fields, models
from odoo.addons.isecure_bank_statement.models import gateway
from odoo.addons.isecure_bank_statement.models.camt import Hold
from odoo.addons.isecure_reconciliation.models.connection import reference
from odoo.exceptions import UserError
from stdnum import iban

from . import ubl


def _after_commit(registry, uid, company, delivery_id):
    # Commit the one-shot claim before network I/O. A repeated callback can
    # only claim an approval which has never reached the transport.
    context = {"allowed_company_ids": [company]}
    with registry.cursor() as cr:
        env = api.Environment(cr, uid, context)
        if not env["isecure.maventa.delivery"].browse(delivery_id)._claim():
            return
    with registry.cursor() as cr:
        env = api.Environment(cr, uid, context)
        env["isecure.maventa.delivery"].browse(delivery_id)._submit_once()


class AccountMove(models.Model):
    _inherit = "account.move"

    def action_isecure_maventa(self):
        self.ensure_one()
        self = self.with_context({}, allowed_company_ids=[self.env.company.id])
        self.check_access("read")
        deliveries = self.env["isecure.maventa.delivery"]
        self.lock_for_update()
        delivery = deliveries.search([("move_id", "=", self.id)], limit=1)
        if not delivery:
            sources = self.env["isecure.maventa.source"].search(
                [
                    ("company_id", "=", self.env.company.id),
                    ("enabled", "=", True),
                    ("allow_sending", "=", True),
                ]
            )
            if len(sources) != 1:
                raise UserError(
                    self.env._("Enable sending on exactly one Maventa source for this company.")
                )
            vals = self._maventa_document(sources, prepare=True)
            delivery = (
                deliveries.with_context({}, allowed_company_ids=[self.env.company.id])
                .sudo()
                .create(
                    dict(
                        vals,
                        state="review",
                        move_id=self.id,
                        source_id=sources.id,
                        invoice_uuid=str(uuid4()),
                    )
                )
            )
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Maventa delivery"),
            "res_model": deliveries._name,
            "res_id": delivery.id,
            "view_mode": "form",
            "target": "current",
        }

    def _maventa_document(self, source, prepare=False):
        self.ensure_one()
        self.check_access("read")
        source._begin()
        partner = self.commercial_partner_id
        if (
            self.is_move_sent
            or self.state != "posted"
            or self.move_type not in ("out_invoice", "out_refund")
            or self.company_id != self.env.company
            or self.currency_id.name != "EUR"
            or self.amount_total <= 0
            or self.company_id.country_code != "FI"
            or partner.country_code != "FI"
            or not partner.is_company
            or not source.allow_sending
            or source.connection_id.bank != "maventa"
            or source.buyer_bid != self.company_id.company_registry
            or source.buyer_bid == partner.company_registry
            or not source.sender_uuid
        ):
            raise UserError(
                self.env._(
                    "Check the posted Finnish EUR invoice, company IDs and dedicated Maventa connection."
                )
            )
        xml, errors = self.env["account.edi.xml.ubl_bis3"]._export_invoice(self)
        if errors:
            raise UserError("\n".join(sorted(str(error) for error in errors)))
        sign = -1 if self.move_type == "out_refund" else 1
        try:
            if (
                not UUID(source.sender_uuid).int
                or str(UUID(source.sender_uuid)) != source.sender_uuid
            ):
                raise ValueError
            if sign < 0 and self.reversed_entry_id:
                original = self.reversed_entry_id
                if (
                    original.move_type != "out_invoice"
                    or original.state != "posted"
                    or original.company_id != self.company_id
                    or original.commercial_partner_id != partner
                    or original.currency_id != self.currency_id
                ):
                    raise ValueError
                xml = ubl.reference_credit(xml, original.name)
            root = ubl.document(
                xml,
                self.name,
                self.invoice_date,
                sign * round(self.amount_untaxed * 100),
                sign * round(self.amount_total * 100),
            )
            ubl.address(root, "Supplier", source.buyer_bid)
            recipient = ubl.address(root, "Customer", partner.company_registry or "")
            if sign > 0:
                bank = self.partner_bank_id
                if not bank or not bank.allow_out_payment:
                    raise UserError(
                        self.env._(
                            "Select a trusted company bank account on the invoice before sending."
                        )
                    )
                if (
                    bank.partner_id != self.company_id.partner_id
                    or not iban.is_valid(bank.sanitized_acc_number)
                    or iban.compact(ubl.value(root, "a:PaymentMeans/a:PayeeFinancialAccount/b:ID"))
                    != bank.sanitized_acc_number
                    or not reference(self.payment_reference)
                    or reference(ubl.value(root, "a:PaymentMeans/b:PaymentID"))
                    != reference(self.payment_reference)
                    or ubl.value(root, "b:DueDate") != self.invoice_date_due.isoformat()
                ):
                    raise UserError(
                        self.env._(
                            "Choose the company's IBAN, a valid Finnish or RF payment reference and a due date."
                        )
                    )
            digest = sha256(xml).hexdigest()
            if source.include_pdf and prepare:
                pdf, _ = self.env["ir.actions.report"]._render_qweb_pdf(
                    "account.account_invoices", self.ids
                )
                xml = ubl.embed_pdf(xml, pdf)
                if len(xml) > ubl.LIMIT:
                    raise ValueError
        except ValueError:
            raise UserError(
                self.env._(
                    "Check Maventa UUID, Finnish 0216 Peppol IDs, invoice totals and the 2 MiB limit."
                )
            ) from None
        return dict(
            sender_uuid=source.sender_uuid,
            recipient=recipient,
            document_hash=digest,
            include_pdf=source.include_pdf,
            xml=base64.b64encode(xml),
            filename="invoice.xml",
        )


class Delivery(models.Model):
    _name = "isecure.maventa.delivery"
    _description = "Maventa delivery"
    _rec_name = "move_id"
    _check_company_auto = True
    _one_move = models.Constraint("UNIQUE(move_id)", "This invoice already has a delivery.")
    _one_uuid = models.Constraint(
        "UNIQUE(invoice_uuid)", "This submission ID has already been used."
    )

    move_id = fields.Many2one(
        "account.move", required=True, check_company=True, ondelete="restrict"
    )
    source_id = fields.Many2one(
        "isecure.maventa.source", required=True, check_company=True, ondelete="restrict"
    )
    company_id = fields.Many2one(related="move_id.company_id", store=True, index=True)
    invoice_uuid = fields.Char(required=True, copy=False)
    sender_uuid = fields.Char(required=True)
    recipient = fields.Char(required=True)
    document_hash = fields.Char(required=True, string="Source XML SHA-256")
    include_pdf = fields.Boolean()
    xml = fields.Binary(required=True, attachment=False)
    filename = fields.Char()
    customer_id = fields.Many2one(related="move_id.commercial_partner_id")
    currency_id = fields.Many2one(related="move_id.currency_id")
    amount = fields.Monetary(related="move_id.amount_total")
    due_date = fields.Date(related="move_id.invoice_date_due")
    approved_by = fields.Many2one("res.users")
    approved_at = fields.Datetime()
    checked_at = fields.Datetime()
    state = fields.Selection(
        [
            ("review", "Review"),
            ("approved", "Approved"),
            ("unknown", "Unconfirmed"),
            ("pending", "Pending"),
            ("delivered", "Delivered"),
            ("failed", "Failed"),
        ],
        default="review",
        required=True,
    )

    def _lock(self):
        self.ensure_one()
        self.check_access("read")
        if self.company_id != self.env.company:
            raise UserError(self.env._("Switch to the invoice company first."))
        self.move_id.check_access("write")
        self.move_id.lock_for_update()
        self.lock_for_update()

    def _validate_snapshot(self):
        if (
            os.getenv("ISECURE_ENABLE_PRODUCTION") != "yes"
            or os.getenv("ISECURE_ENABLE_MAVENTA_SEND") != "yes"
        ):
            raise UserError(self.env._("Maventa sending is disabled on this server."))
        if not hasattr(ISECureClient, "send_maventa_invoice") or not hasattr(
            ISECureClient, "maventa_invoice_status"
        ):
            raise UserError(
                self.env._(
                    "Install the ISECure Python SDK with Maventa sending support (2.3 or later)."
                )
            )
        current = self.move_id._maventa_document(self.source_id)
        if any(
            current[k] != self[k]
            for k in ("recipient", "document_hash", "sender_uuid", "include_pdf")
        ):
            raise UserError(
                self.env._("The document or connection changed. Discard and review a new copy.")
            )

    def action_discard(self):
        self._lock()
        if self.state not in ("review", "approved"):
            raise UserError(self.env._("Only an unsent preview can be discarded."))
        self.sudo().unlink()
        return {"type": "ir.actions.act_window_close"}

    def action_approve(self):
        self = self.with_context({}, allowed_company_ids=[self.env.company.id])
        self._lock()
        if self.state != "review":
            raise UserError(self.env._("Submission already requested. Check delivery instead."))
        self._validate_snapshot()
        self.sudo().write(
            {"state": "approved", "approved_at": fields.Datetime.now(), "approved_by": self.env.uid}
        )
        return self._schedule()

    def action_resume(self):
        self = self.with_context({}, allowed_company_ids=[self.env.company.id])
        self._lock()
        if self.state != "approved":
            raise UserError(self.env._("Already submitted. Check delivery instead."))
        self._validate_snapshot()
        return self._schedule()

    def _schedule(self):
        registry, uid, company, record = (
            self.env.registry,
            self.env.uid,
            self.company_id.id,
            self.id,
        )
        self.env.cr.postcommit.add(lambda: _after_commit(registry, uid, company, record))
        return {"type": "ir.actions.client", "tag": "reload"}

    def _claim(self):
        self._lock()
        if self.state != "approved":
            return False
        self._validate_snapshot()
        self.sudo().write({"state": "unknown"})
        return True

    def _submit_once(self):
        self._lock()
        if self.state != "unknown":
            return
        try:
            self._validate_snapshot()
            with gateway.session(self.source_id.connection_id, provider="maventa") as client:
                status = client.send_maventa_invoice(
                    self.invoice_uuid,
                    company_uuid=self.sender_uuid,
                    recipient=self.recipient,
                    xml=base64.b64decode(self.with_context(bin_size=False).xml, validate=True),
                )
        except (Hold, UserError, ValueError):
            return
        self._record_delivery(status)

    def _record_delivery(self, status):
        if status not in ("PENDING", "DELIVERED", "FAILED"):
            raise UserError(self.env._("Maventa has not confirmed the delivery status."))
        if status == "DELIVERED":
            self.move_id.write({"is_move_sent": True})
        self.sudo().write({"state": status.lower(), "checked_at": fields.Datetime.now(), "check_issue":False})

    def action_refresh(self):
        self = self.with_context({}, allowed_company_ids=[self.env.company.id])
        self._lock()
        if self.state not in ("pending", "unknown"):
            raise UserError(self.env._("Only outstanding deliveries can be checked."))
        self.source_id._begin()
        if not hasattr(ISECureClient, "maventa_invoice_status"):
            raise UserError(
                self.env._(
                    "Install the ISECure Python SDK with Maventa sending support (2.3 or later)."
                )
            )
        if self.sender_uuid != self.source_id.sender_uuid:
            raise UserError(self.env._("Restore the original Maventa company to check status."))
        try:
            with gateway.session(self.source_id.connection_id, provider="maventa") as client:
                status = client.maventa_invoice_status(self.invoice_uuid)
        except (Hold, ValueError):
            raise UserError(
                self.env._(
                    "Delivery unconfirmed. Check again later or verify the UUID in Maventa. Do not resend."
                )
            ) from None
        self._record_delivery(status)
        return True
