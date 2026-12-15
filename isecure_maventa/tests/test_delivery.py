# SPDX-License-Identifier: AGPL-3.0-or-later
import base64
import json
import os
from unittest.mock import patch

from odoo import Command, fields
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.addons.isecure_bank_statement.models import gateway
from odoo.addons.isecure_bank_statement.models.camt import Hold
from odoo.exceptions import UserError
from odoo.tests import tagged

from ..models import outgoing, ubl
from ..models.connection import bill

COMPANY = "123e4567-e89b-42d3-a456-426614174000"


@tagged("post_install", "-at_install")
class TestMaventaDelivery(AccountTestInvoicingCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        company = cls.env.company
        company.currency_id = cls.env.ref("base.EUR")
        for partner, bid in [(company.partner_id, "1234567-1"), (cls.partner_a, "2345678-0")]:
            partner.write(
                {
                    "is_company": True,
                    "country_id": cls.env.ref("base.fi").id,
                    "street": "Test 1",
                    "zip": "00100",
                    "city": "Helsinki",
                    "company_registry": bid,
                    "vat": "FI" + bid.replace("-", ""),
                    "peppol_eas": "0216",
                    "peppol_endpoint": "0037" + bid.replace("-", ""),
                }
            )
        cls.seller_bank = (
            cls.env["res.partner.bank"]
            .sudo()
            .create(
                {
                    "partner_id": company.partner_id.id,
                    "acc_number": "FI2112345600000785",
                    "allow_out_payment": True,
                }
            )
        )
        journal = cls.company_data["default_journal_purchase"]
        cls.conn = cls.env["isecure.bank.connection"].create(
            {
                "bank": "maventa",
                "journal_id": journal.id,
                "profile": "test_invoices",
                "start_date": "2020-01-01",
                "enabled": True,
            }
        )
        cls.source = cls.env["isecure.maventa.source"].create(
            {
                "connection_id": cls.conn.id,
                "enabled": True,
                "allow_sending": True,
                "sender_uuid": COMPANY,
                "buyer_bid": "1234567-1",
                "journal_id": journal.id,
                "expense_id": cls.company_data["default_account_expense"].id,
                "tax_id": cls.tax_purchase_a.id,
                "purchase_tax_ids": [Command.set(cls.tax_purchase_a.ids)],
            }
        )

    def setUp(self):
        super().setUp()
        self.startPatcher(
            patch.dict(
                os.environ, ISECURE_ENABLE_PRODUCTION="yes", ISECURE_ENABLE_MAVENTA_SEND="yes"
            )
        )
        # The default read-only installation can run these unit tests on SDK 2.2.
        # The shell test separately checks the actual SDK and transaction callbacks.
        self.startPatcher(
            patch.object(
                outgoing, "ISECureClient", spec=["send_maventa_invoice", "maventa_invoice_status"]
            )
        )
        self.client = self.startPatcher(
            patch.object(gateway, "session")
        ).return_value.__enter__.return_value

    def invoice(self, kind="out_invoice", original=None):
        invoice = self.env["account.move"].create(
            {
                "partner_id": self.partner_a.id,
                "move_type": kind,
                "reversed_entry_id": original.id if original else False,
                "invoice_date": fields.Date.today(),
                "partner_bank_id": self.seller_bank.id,
                "payment_reference": "8700042001",
                "invoice_origin": "Order 12",
                "invoice_line_ids": [
                    Command.create(
                        {
                            "name": "Service",
                            "quantity": 2,
                            "price_unit": 50,
                            "tax_ids": [Command.set(self.tax_sale_a.ids)],
                        }
                    )
                ],
            }
        )
        invoice.action_post()
        return invoice

    def preview(self, move):
        return self.env["isecure.maventa.delivery"].browse(move.action_isecure_maventa()["res_id"])

    def test_return_and_discard(self):
        invoice = self.invoice()
        first = self.preview(invoice)
        self.assertEqual(self.preview(invoice), first)
        self.assertEqual(first.state, "review")
        self.assertEqual(first.recipient, "0216:003723456780")
        first.action_discard()
        self.assertFalse(first.exists())
        self.assertNotEqual(first, self.preview(invoice))
        self.client.send_maventa_invoice.assert_not_called()

    def test_approval_and_tracking(self):
        delivery = self.preview(self.invoice())
        self.client.send_maventa_invoice.return_value = "PENDING"
        delivery.action_approve()
        self.assertEqual(delivery.state, "approved")
        self.assertTrue(delivery._claim())
        self.assertFalse(delivery._claim())
        self.assertEqual(delivery.state, "unknown")
        self.client.send_maventa_invoice.assert_not_called()
        delivery._submit_once()
        self.assertEqual(delivery.state, "pending")
        with self.assertRaises(UserError):
            delivery.action_approve()
        with self.assertRaises(UserError):
            delivery.action_discard()
        self.client.maventa_invoice_status.return_value = "DELIVERED"
        delivery.action_refresh()
        self.assertEqual(delivery.state, "delivered")
        self.assertTrue(delivery.move_id.is_move_sent)
        self.client.send_maventa_invoice.assert_called_once()

    def test_uncertain_credit(self):
        delivery = self.preview(self.invoice("out_refund"))
        self.assertIn(b"CreditNote", base64.b64decode(delivery.xml))
        delivery.action_approve()
        self.assertTrue(delivery._claim())
        self.client.send_maventa_invoice.side_effect = Hold("lost")
        delivery._submit_once()
        self.assertEqual(delivery.state, "unknown")
        with self.assertRaises(UserError):
            delivery.action_approve()
        self.assertFalse(delivery._claim())
        with self.assertRaises(UserError):
            delivery.action_resume()
        self.client.maventa_invoice_status.return_value = "FAILED"
        delivery.action_refresh()
        self.assertEqual(delivery.state, "failed")
        self.client.send_maventa_invoice.assert_called_once()

    def test_disabled_or_changed(self):
        delivery = self.preview(self.invoice())
        with patch.dict(os.environ, ISECURE_ENABLE_MAVENTA_SEND="no"), self.assertRaises(UserError):
            delivery.action_approve()
        self.source.include_pdf = True
        with self.assertRaises(UserError):
            delivery.action_approve()
        self.client.send_maventa_invoice.assert_not_called()

    def test_import_verified_xml(self):
        move = self.invoice()
        xml = base64.b64decode(self.preview(move).xml)
        xml = (
            xml.replace(b"12345671", b"tmpid")
            .replace(b"23456780", b"12345671")
            .replace(b"tmpid", b"23456780")
        )
        xml = ubl.embed_pdf(xml, b"%PDF-1.4\n%%EOF")
        raw = json.dumps(
            {
                "id": COMPANY,
                "number": move.name,
                "date": move.invoice_date.isoformat(),
                "date_due": move.invoice_date_due.isoformat(),
                "sum": move.amount_untaxed,
                "sum_tax": move.amount_total,
                "currency": "EUR",
                "reference": move.payment_reference,
                "status": "DELIVERED",
                "sender": {"country": "FI", "bid": "2345678-0"},
                "recipient": {"country": "FI", "bid": "1234567-1"},
            }
        ).encode()
        with self.assertRaises(ValueError):
            self.source._import_bill(raw, xml.replace(b"EUR", b"SEK"))
        for old, new in [
            (b"FI23456780", b"FI12345671"),
            (b"15.00", b"14.00"),
            (b"8700042001", b"8700042002"),
        ]:
            with self.subTest(field=old), self.assertRaises(ValueError):
                self.source._import_bill(raw, xml.replace(old, new))
        self.source.structured = True
        self.client.list_files.return_value = {
            "data": {
                "ResponseCode": "00",
                "FileDescriptors": [
                    {"FileType": "MAVENTA_INVOICE_JSON_V1", "FileReference": "opaque"}
                ],
            }
        }
        self.client.download_file_bytes.side_effect = [raw, xml, raw]
        self.source.action_fetch()
        self.source.action_fetch()
        self.assertEqual(self.client.download_file_bytes.call_count, 3)
        draft = self.env["account.move"].search(
            [("move_type", "=", "in_invoice"), ("ref", "=", move.name)]
        )
        self.assertEqual(len(draft), 1)
        self.assertEqual(draft.state, "draft")
        self.assertEqual(draft.amount_total, move.amount_total)
        self.assertEqual(draft.invoice_line_ids.name, "Service")
        self.assertEqual(
            self.env["ir.attachment"].search_count(
                [
                    ("res_model", "=", "account.move"),
                    ("res_id", "=", draft.id),
                    ("name", "in", ["invoice.xml", "invoice-1.pdf"]),
                ]
            ),
            2,
        )

    def test_denies_changed_approved_preview_and_invalid_documents(self):
        move = self.invoice()
        delivery = self.preview(move)
        self.partner_a.street = "New address"
        with self.assertRaises(UserError):
            delivery.action_approve()
        delivery.action_discard()
        move.is_move_sent = True
        with self.assertRaises(UserError):
            self.preview(move)
        self.client.send_maventa_invoice.assert_not_called()

    def test_supplier_credit_and_ambiguous_tax(self):
        move = self.invoice("out_refund")
        xml = base64.b64decode(self.preview(move).xml)
        xml = (
            xml.replace(b"12345671", b"tmpid")
            .replace(b"23456780", b"12345671")
            .replace(b"tmpid", b"23456780")
        )
        raw = json.dumps(
            {
                "id": COMPANY,
                "number": move.name,
                "date": move.invoice_date.isoformat(),
                "sum": -move.amount_untaxed,
                "sum_tax": -move.amount_total,
                "currency": "EUR",
                "status": "DELIVERED",
                "sender": {"country": "FI", "bid": "2345678-0"},
                "recipient": {"country": "FI", "bid": "1234567-1"},
            }
        ).encode()
        self.source.purchase_tax_ids |= self.tax_purchase_b
        with self.assertRaises(UserError):
            self.source._import_bill(raw, xml)
        self.source.purchase_tax_ids = self.tax_purchase_a
        self.source._import_bill(raw, xml)
        draft = self.env["account.move"].search(
            [("move_type", "=", "in_refund"), ("ref", "=", move.name)]
        )
        self.assertEqual(draft.amount_total, move.amount_total)
        self.assertEqual(draft.state, "draft")

    def test_unknown_status_does_not_change_or_resend(self):
        delivery = self.preview(self.invoice())
        delivery.action_approve()
        self.assertTrue(delivery._claim())
        self.client.maventa_invoice_status.side_effect = Hold("No confirmation")
        with self.assertRaises(UserError):
            delivery.action_refresh()
        self.assertEqual(delivery.state, "unknown")
        self.client.send_maventa_invoice.assert_not_called()

    def test_old_sdk_and_wrong_company_stop_before_sending(self):
        delivery = self.preview(self.invoice())
        with patch.object(outgoing, "ISECureClient", object), self.assertRaises(UserError):
            delivery.action_approve()
        self.assertEqual(delivery.state, "review")
        self.source.structured = True
        self.source.buyer_bid = "2345678-0"
        with self.assertRaises(UserError):
            self.source.action_fetch()
        self.client.send_maventa_invoice.assert_not_called()
        self.client.list_files.assert_not_called()

    def test_pdf_is_part_of_the_approved_bytes(self):
        self.source.include_pdf = True
        pdf = b"%PDF-1.4\n%%EOF"
        with patch.object(
            type(self.env["ir.actions.report"]), "_render_qweb_pdf", return_value=(pdf, "pdf")
        ):
            delivery = self.preview(self.invoice())
        xml = base64.b64decode(delivery.xml)
        self.assertIn(base64.b64encode(pdf), xml)
        self.client.send_maventa_invoice.return_value = "PENDING"
        delivery.action_approve()
        self.assertTrue(delivery._claim())
        delivery._submit_once()
        self.assertEqual(self.client.send_maventa_invoice.call_args.kwargs["xml"], xml)

    def test_scheduled_collect_opt_in_isolation_and_replay(self):
        self.source._cron_bills()
        self.client.list_files.assert_not_called()
        self.source.collect_bills = True
        self.client.list_files.return_value = {
            "data": {
                "ResponseCode": "00",
                "FileDescriptors": [
                    {"FileType": "MAVENTA_INVOICE_JSON_V1", "FileReference": str(i)}
                    for i in range(6)
                ],
            }
        }
        raw = json.dumps(
            {
                "id": COMPANY,
                "number": "SCHED-42",
                "date": "2026-08-10",
                "date_due": "2026-08-14",
                "sum": 100,
                "sum_tax": 100 + self.tax_purchase_a.amount,
                "currency": "EUR",
                "reference": "8700042001",
                "status": "DELIVERED",
                "sender": {"country": "FI", "bid": "2345678-0"},
                "recipient": {"country": "FI", "bid": "1234567-1"},
            }
        ).encode()
        self.client.download_file_bytes.side_effect = lambda kind, ref: (
            raw if ref == "1" else b"invalid"
        )
        for issue_count in (4, 5):
            self.source._cron_bills()
            self.assertEqual(self.source.outstanding_issues, issue_count)
            self.assertTrue(self.source.last_poll)
            self.assertTrue(self.source.last_problem)
        self.assertEqual(self.client.download_file_bytes.call_count, 10)
        bills = self.env["account.move"].search([("ref", "=", "SCHED-42")])
        self.assertEqual(len(bills), 1)
        self.assertEqual(bills.state, "draft")
        self.conn.enabled = False
        self.source._cron_bills()
        self.assertEqual(self.client.list_files.call_count, 2)

    def test_scheduled_failure_rolls_back_and_hides_provider_data(self):
        self.source.collect_bills = True
        self.client.list_files.side_effect = Hold("sensitive provider detail")
        self.source._cron_bills()
        self.assertFalse(self.source.sudo().poll_history)
        self.assertTrue(self.source.last_problem)
        self.assertNotIn("sensitive", self.source.poll_result)

    def test_tracking_never_submits_even_after_lost_reply(self):
        delivery = self.preview(self.invoice())
        self.source.track_deliveries = True
        delivery._cron_deliveries()
        delivery.action_approve()
        delivery._cron_deliveries()
        self.client.maventa_invoice_status.assert_not_called()
        self.assertTrue(delivery._claim())
        self.client.maventa_invoice_status.side_effect = [Hold("temporary"), "PENDING", "DELIVERED"]
        delivery._cron_deliveries()
        self.assertTrue(delivery.check_issue)
        self.assertEqual(delivery.state, "unknown")
        delivery._cron_deliveries()
        self.assertFalse(delivery.check_issue)
        self.assertEqual(delivery.state, "pending")
        delivery._cron_deliveries()
        self.assertEqual(delivery.state, "delivered")
        delivery._cron_deliveries()
        self.assertEqual(self.client.maventa_invoice_status.call_count, 3)
        self.client.send_maventa_invoice.assert_not_called()

    def test_inbox_rotation_prioritizes_new_and_rechecks_failures(self):
        from ..models.background import batch

        refs = [str(n) for n in range(20)]
        _, _, prior = batch(refs, [])
        current, selected, history = batch(["late", *refs[5:], *refs[:5]], prior)
        self.assertIn("late", [current[k] for k in selected])
        self.assertIn(prior[0], selected)
        self.assertEqual(len(history), 9)
        self.assertEqual(batch([], history), ({}, [], []))
        with self.assertRaises(ValueError):
            batch(["bad"] * 1001, [])

    def test_inbox_network_failure_rolls_back_whole_batch(self):
        self.source.collect_bills = True
        self.client.list_files.return_value = {
            "data": {
                "ResponseCode": "00",
                "FileDescriptors": [
                    {"FileType": "MAVENTA_INVOICE_JSON_V1", "FileReference": str(i)}
                    for i in range(2)
                ],
            }
        }
        raw = json.dumps(
            {
                "id": COMPANY,
                "number": "ROLLBACK-42",
                "date": "2026-08-10",
                "date_due": "2026-08-14",
                "sum": 100,
                "sum_tax": 100 + self.tax_purchase_a.amount,
                "currency": "EUR",
                "reference": "8700042001",
                "status": "DELIVERED",
                "sender": {"country": "FI", "bid": "2345678-0"},
                "recipient": {"country": "FI", "bid": "1234567-1"},
            }
        ).encode()
        self.client.download_file_bytes.side_effect = [raw, Hold("lost"), raw, raw]
        self.source._cron_bills()
        self.assertFalse(self.source.sudo().poll_history)
        domain = [("ref", "=", "ROLLBACK-42")]
        self.assertFalse(self.env["account.move"].search_count(domain))
        self.source._cron_bills()
        self.assertEqual(self.env["account.move"].search_count(domain), 1)
        self.assertEqual(self.source.outstanding_issues, 0)

    def test_internal_stage_credit_with_zero_payable(self):
        original = self.invoice()
        credit = self.invoice("out_refund", original)
        self.assertEqual(credit.amount_residual, 0)
        xml = base64.b64decode(self.preview(credit).xml)
        self.assertEqual(ubl.reference_credit(xml, original.name), xml)
        with self.assertRaises(ValueError):
            ubl.reference_credit(xml, "OTHER")
        meta = {
            "id": COMPANY,
            "date": credit.invoice_date.isoformat(),
            "date_due": None,
            "number": credit.name,
            "currency": "EUR",
            "reference": "8700042001",
            "source_format": "PEPPOLBIS30",
            "origin": "INTERNAL",
            "status": "DELIVERED",
            "sum": credit.amount_tax,
            "sum_tax": 0,
            "sender": {"country": "FI", "bid": "FI12345671"},
            "recipient": {"country": "FI", "bid": "FI23456780"},
        }
        raw = json.dumps(meta).encode()
        with self.assertRaises(ValueError):
            bill(raw)
        _, number, issued, _, net, gross, _, seller, buyer = bill(raw, xml)
        self.assertEqual((seller, buyer), ("1234567-1", "2345678-0"))
        self.assertEqual((net, gross), (-10000, -11500))
        root = ubl.document(xml, number, issued, net, gross)
        self.assertEqual(
            ubl.value(root, "a:BillingReference/a:InvoiceDocumentReference/b:ID"), original.name
        )
        for changes in (
            {"origin": "OTHER"},
            {"sum": credit.amount_tax + 0.01},
            {"source_format": "FINVOICE30"},
        ):
            with self.assertRaises(ValueError):
                bill(json.dumps(dict(meta, **changes)).encode(), xml)
        for element, replacement in [
            ("a:LegalMonetaryTotal/b:PrepaidAmount", "114.99"),
            ("a:LegalMonetaryTotal/b:PayableAmount", "0.01"),
            ("a:BillingReference/a:InvoiceDocumentReference/b:ID", credit.name),
            ("a:TaxTotal/b:TaxAmount", "0.00"),
        ]:
            doc = ubl._parse(xml)
            ubl.one(doc, element).text = replacement
            with self.assertRaises(ValueError):
                bill(raw, ubl.etree.tostring(doc))

    def test_refuse_new_billing_reference_on_sales_invoice(self):
        move = self.invoice()
        xml = base64.b64decode(self.preview(move).xml)
        with self.assertRaises(ValueError):
            ubl.reference_credit(xml, "incorrect")
        with self.assertRaises(ValueError):
            ubl.offset_totals(xml, 1500)
