# SPDX-License-Identifier: AGPL-3.0-or-later
import base64
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from odoo import Command, fields
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.addons.isecure_bank_statement.models import gateway
from odoo.addons.isecure_bank_statement.models.camt import Hold
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged
from stdnum import iban

from ..models import feedback, sepa


def synthetic(n):
    body = str(n) * 14
    return "FI" + iban.calc_check_digits("FI00" + body) + body


def fixture(env, debtor, beneficiary):
    company = env.company
    company.currency_id = env.ref("base.EUR")
    company.partner_id.write(
        {
            "country_id": env.ref("base.fi").id,
            "street": "Demo 1",
            "city": "Helsinki",
            "zip": "00100",
        }
    )
    bank = env["res.bank"].create(
        {"name": "Simulator", "bic": "OKOYFIHH", "country": env.ref("base.fi").id}
    )
    partner = env["res.partner"].create(
        {
            "name": "Test Supplier",
            "country_id": env.ref("base.fi").id,
            "city": "Turku",
            "street": "Demo 2",
            "zip": "20100",
        }
    )
    target = env["res.partner.bank"].create(
        {
            "partner_id": partner.id,
            "bank_id": bank.id,
            "acc_number": beneficiary,
            "allow_out_payment": True,
        }
    )
    method = env.ref("account_banking_sepa_credit_transfer.sepa_credit_transfer")
    method.pain_version = sepa.PAIN
    journal = env["account.journal"].create(
        {
            "type": "bank",
            "name": "SEPA test",
            "code": "SEPT",
            "bank_acc_number": debtor,
            "bank_id": bank.id,
            "outbound_payment_method_line_ids": [Command.create({"payment_method_id": method.id})],
        }
    )
    mode = env["account.payment.mode"].create(
        {
            "name": "SEPA test",
            "company_id": company.id,
            "payment_method_id": method.id,
            "bank_account_link": "fixed",
            "fixed_journal_id": journal.id,
        }
    )
    conn = env["isecure.bank.connection"].create(
        {
            "journal_id": journal.id,
            "profile": "simulator",
            "start_date": fields.Date.today(),
            "enabled": True,
        }
    )
    return conn, mode, target


def make_order(env, mode, target, amount=23.45):
    order = env["account.payment.order"].create(
        {
            "payment_mode_id": mode.id,
            "date_prefered": "fixed",
            "date_scheduled": fields.Date.today() + timedelta(days=2),
        }
    )
    env["account.payment.line"].create(
        {
            "order_id": order.id,
            "partner_id": target.partner_id.id,
            "partner_bank_id": target.id,
            "amount_currency": amount,
            "currency_id": env.ref("base.EUR").id,
            "communication": "Synthetic invoice",
        }
    )
    order.draft2open()
    return order


@tagged("post_install", "-at_install")
class TestPayment(AccountTestInvoicingCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.user.group_ids += cls.env.ref("account_payment_order.group_account_payment")
        cls.env.user.group_ids += cls.env.ref("isecure_bank_payment.group_approver")
        cls.conn, cls.mode, cls.target = fixture(cls.env, synthetic(1), synthetic(2))

    def setUp(self):
        super().setUp()
        self.startPatcher(patch.object(gateway, "read_profile", return_value={}))
        self.order = make_order(self.env, self.mode, self.target)

    def prepare(self):
        action = self.order.action_isecure_prepare()
        return self.env["isecure.payment"].browse(action["res_id"])

    def test_generate_and_freeze(self):
        file = self.prepare()
        self.assertEqual(self.prepare(), file)
        self.assertEqual(file.count, 1)
        self.assertEqual(file.amount, 23.45)
        self.assertIn(self.target.sanitized_acc_number, file.preview)
        self.assertEqual(file._validate_order()[1], base64.b64decode(file.payload))
        with self.assertRaises(UserError):
            self.order.generated2uploaded()
        with self.assertRaises(UserError):
            self.order.post_and_reconcile()
        with self.assertRaises(UserError):
            self.order.action_cancel()
        with self.assertRaises(UserError):
            file.action_post()
        self.assertEqual(self.order.payment_ids.state, "draft")

    def report(self, file, status="ACCP", tx="ACSC", amount="23.45", batch=None):
        payment = self.order.payment_ids
        return f"""<Document xmlns="{sepa.S['']}"><CstmrPmtStsRpt>
        <GrpHdr><MsgId>REPORT</MsgId></GrpHdr>
        <OrgnlGrpInfAndSts><OrgnlMsgId>{file.message}</OrgnlMsgId>
        <OrgnlMsgNmId>{sepa.PAIN}</OrgnlMsgNmId><OrgnlNbOfTxs>1</OrgnlNbOfTxs>
        <GrpSts>{status}</GrpSts></OrgnlGrpInfAndSts>
        <OrgnlPmtInfAndSts><OrgnlPmtInfId>{batch or file.message[:28]+"-1"}</OrgnlPmtInfId>
        <PmtInfSts>{status}</PmtInfSts><TxInfAndSts><OrgnlInstrId>{payment.id}</OrgnlInstrId>
        <OrgnlEndToEndId>{payment.id}</OrgnlEndToEndId><TxSts>{tx}</TxSts>
        <OrgnlTxRef><Amt><InstdAmt Ccy="EUR">{amount}</InstdAmt></Amt></OrgnlTxRef>
        </TxInfAndSts></OrgnlPmtInfAndSts></CstmrPmtStsRpt></Document>""".encode()

    def attempted(self):
        item = self.prepare()
        item.sudo().write({"state": "sent", "attempted_at": fields.Datetime.now()})
        return item

    def test_simulator_finishes_at_transaction_level(self):
        item = self.attempted()
        item.sudo()._apply(self.conn, "bank-report", self.report(item))
        self.assertEqual(item.state, "completed")
        self.assertEqual(item.reports.detail, "ACCP, ACSC")
        self.assertEqual(self.order.payment_ids.state, "draft")
        item.sudo()._apply(self.conn, "earlier", self.report(item, tx="PDNG"))
        self.assertEqual(item.state, "completed")
        item.sudo()._apply(self.conn, "conflict", self.report(item, status="RJCT", tx="RJCT"))
        self.assertEqual(item.state, "review")
        with self.assertRaises(UserError):
            item.action_post()

    def test_wrong_report_amount_blocks_completion(self):
        item = self.attempted()
        item.sudo()._apply(self.conn, "report", self.report(item, "ACSC", "ACSC", "23.46"))
        self.assertEqual(item.state, "review")

    def test_feedback_never_guesses(self):
        item = self.attempted()
        unrelated = self.report(item).replace(item.message.encode(), b"different")
        item.sudo()._apply(self.conn, "another", unrelated)
        item.sudo()._apply(self.conn, "bad", b"Not XML")
        self.assertFalse(item.reports)
        self.assertEqual(item.state, "sent")
        item.sudo()._apply(self.conn, "wrong", self.report(item, batch="unknown"))
        self.assertEqual(item.state, "review")
        self.assertTrue(item.reports.original)

    def test_accounting_only_after_execution_and_manual_confirmation(self):
        item = self.attempted()
        item.sudo()._apply(self.conn, "bank-report", self.report(item))
        self.assertEqual(self.order.state, "generated")
        item.action_post()
        self.assertEqual(self.order.state, "uploaded")
        self.assertNotEqual(self.order.payment_ids.state, "draft")
        with self.assertRaises(UserError):
            item.action_post()

    def test_block_before_transport(self):
        item = self.prepare()
        self.order.payment_ids.write({"amount": 88.40})
        with self.assertRaises(UserError):
            item._validate_order()
        self.assertEqual(item.state, "draft")

    def test_changes_to_profile_identity_stop_upload(self):
        item = self.prepare()
        with patch.object(gateway, "read_profile", return_value={"data": {"company": "Changed"}}):
            with self.assertRaises(UserError):
                item._validate_order()

    def test_unsigned_and_malformed_signatures(self):
        item = self.prepare()
        for value in (
            "",
            "random",
            "-----BEGIN PGP SIGNATURE-----\nZg==\n-----END PGP SIGNATURE-----",
        ):
            with self.assertRaises(UserError):
                item._approve(value)
        self.assertEqual(item.state, "draft")

    def test_cancel_before_send_closes_order(self):
        file = self.prepare()
        file.action_cancel()
        self.assertEqual(file.state, "cancelled")
        self.assertEqual(self.order.state, "cancel")
        with self.assertRaises(UserError):
            self.order.cancel2draft()

    def test_mismatch_and_untrusted_beneficiary(self):
        self.target.allow_out_payment = False
        with self.assertRaises(UserError):
            self.prepare()
        self.target.allow_out_payment = True
        self.mode.payment_method_id.pain_version = "pain.001.001.03"
        with self.assertRaises(UserError):
            self.prepare()
        self.assertEqual(self.order.state, "open")

    def test_unrelated_manual_orders_keep_oca_behavior(self):
        action = self.order.open2generated()
        self.assertEqual(action["res_model"], "ir.attachment")
        with self.assertRaises(UserError):
            self.prepare()
        self.assertFalse(self.order.isecure_bound)

    def test_missing_approval_role_and_company(self):
        from odoo.tests import new_test_user

        reviewer = new_test_user(
            self.env,
            login="payments-reviewer",
            groups="account.group_account_manager,account_payment_order.group_account_payment",
        )
        item = self.prepare().with_user(reviewer)
        with self.assertRaises(AccessError):
            item._approve("example")
        with self.assertRaises(AccessError):
            item.write({"state": "queued"})
        other = self.env["res.company"].create({"name": "Other test company"})
        with self.assertRaises(AccessError):
            item.with_context(allowed_company_ids=[other.id]).action_feedback()

    def test_status_variants(self):
        item = self.attempted()
        for group, tx, result in (
            ("ACCP", "PDNG", "pending"),
            ("ACTC", "ACCP", "pending"),
            ("RJCT", "RJCT", "rejected"),
            ("PART", "RJCT", "review"),
            ("ACCP", "RJCT", "review"),
            ("ZZZZ", "ACSC", "review"),
        ):
            _, tree = feedback.parse(self.report(item, group, tx))
            self.assertEqual(feedback.evaluate(tree, base64.b64decode(item.payload))[0], result)
        with self.assertRaises(Hold):
            feedback.parse(self.report(item).replace(b"pain.002.001.10", b"pain.002.001.03"))
        with self.assertRaises(Hold):
            feedback.parse(b"<!DOCTYPE Document>" + self.report(item))

    def test_profile_rules(self):
        import os

        with patch.dict(os.environ, {"ISECURE_ENABLE_PAYMENT_UPLOADS": "no"}):
            with self.assertRaises(Hold):
                sepa.route("osuuspankki", {})
        with patch.dict(
            os.environ,
            {"ISECURE_ENABLE_PAYMENT_UPLOADS": "yes", "ISECURE_ENABLE_PRODUCTION": "yes"},
        ):
            for bank, agreement, customer in (
                ("unknown", "1" * 9, "1"),
                ("nordea", "1" * 7, "1"),
                ("nordea", "1" * 8, "1" * 14),
                ("osuuspankki", "1" * 8, ""),
            ):
                with self.assertRaises(Hold):
                    sepa.route(
                        bank,
                        {
                            "payments": {
                                "agreement": agreement,
                                "customer": customer,
                                "upload": sepa.PAIN,
                                "feedback": sepa.STATUS,
                            }
                        },
                    )

    def test_day_uses_finland_midnight(self):
        from ..models.order import banking_day

        self.assertEqual(banking_day(datetime(2026, 1, 7, 22, 10, tzinfo=timezone.utc)).day, 8)
        self.assertEqual(banking_day(datetime(2026, 7, 7, 21, 10, tzinfo=timezone.utc)).day, 8)

    def test_two_orders_cannot_share_payload(self):
        item = self.prepare()
        other = make_order(self.env, self.mode, self.target, amount=91.23)
        other.action_isecure_prepare()
        self.assertNotEqual(item.message, other.isecure_ids.message)
        self.assertNotEqual(item.digest, other.isecure_ids.digest)
        self.assertEqual(item.amount, 23.45)
        self.assertEqual(other.isecure_ids.amount, 91.23)
        item.sudo().payload = other.isecure_ids.payload
        with self.assertRaises(UserError):
            item._validate_order()

    def test_signature_queue_one_attempt_even_on_timeout(self):
        import isecure_client
        import pgpy
        from pgpy.constants import HashAlgorithm, KeyFlags, PubKeyAlgorithm
        from requests.exceptions import Timeout

        file = self.prepare()
        key = pgpy.PGPKey.new(PubKeyAlgorithm.RSAEncryptOrSign, 2048)
        key.add_uid(
            pgpy.PGPUID.new("Ephemeral Test"), usage={KeyFlags.Sign}, hashes=[HashAlgorithm.SHA256]
        )
        sig = isecure_client.create_pgp_signature(base64.b64decode(file.payload), str(key))
        with self.assertRaises(Hold):
            sepa.signatures(sig + sig)
        wizard = self.env["isecure.payment.approval"].create(
            {"payment_id": file.id, "signature": sig}
        )
        wizard.action_approve()
        with self.assertRaises(UserError):
            file._approve(sig)
        with patch.object(gateway, "client_for") as make:
            client = make.return_value
            client.upload_file_bytes.side_effect = Timeout()
            work = file.sudo()
            self.assertTrue(work._claim())
            self.assertEqual(file.state, "unknown")
            self.assertFalse(work._claim())
            work._send_claimed()
            work._send_claimed()
            self.assertFalse(work._claim())
            self.assertEqual(file.state, "unknown")
            client.upload_file_bytes.assert_called_once_with(
                base64.b64decode(file.payload), file.file_name, sepa.PAIN, [sig.strip()]
            )
            with self.assertRaises(UserError):
                file.action_cancel()
            self.assertFalse(work.signatures)

    def test_approval_invalid_after_source_change(self):
        item = self.prepare()
        item.sudo().write({"state": "queued", "approved_by": self.env.uid})
        self.order.payment_line_ids.communication = "Changed order"
        self.assertFalse(item.sudo()._claim())
        self.assertEqual(item.state, "blocked")
        self.assertFalse(item.attempted_at)

    def test_incomplete_report_is_not_execution(self):
        item = self.attempted()
        import re

        missing = re.sub(b"<TxInfAndSts>.*?</TxInfAndSts>", b"", self.report(item), flags=re.S)
        item.sudo()._apply(self.conn, "missing", missing)
        self.assertEqual(item.state, "pending")
        invalid = self.report(item).replace(b"<OrgnlNbOfTxs>1", b"<OrgnlNbOfTxs>2")
        item.sudo()._apply(self.conn, "wrong-count", invalid)
        self.assertEqual(item.state, "review")

    def test_inline_feedback_and_idempotent_collection(self):
        item = self.prepare().sudo()
        item.write({"state": "queued", "approved_by": self.env.uid, "signatures": "test"})
        with patch.object(gateway, "client_for") as make, patch.object(
            sepa, "signatures", return_value=["detached"]
        ):
            client = make.return_value
            data = self.report(item)
            client.upload_file_bytes.return_value = {
                "ResponseCode": "00",
                "Content": base64.b64encode(data).decode(),
            }
            self.assertTrue(item._claim())
            item._send_claimed()
            self.assertEqual(item.state, "completed")
            self.assertEqual(len(item.reports), 1)
            self.assertEqual(base64.b64decode(item.reports.original), data)
            self.assertEqual(self.order.payment_ids.state, "draft")
            client.list_files.return_value = {
                "data": {
                    "ResponseCode": "00",
                    "FileDescriptors": [{"FileType": sepa.STATUS, "FileReference": "ref"}],
                }
            }
            client.download_file_bytes.return_value = data
            item.action_feedback()
            item.action_feedback()
            self.assertEqual(client.download_file_bytes.call_count, 1)
            self.assertEqual(client.upload_file_bytes.call_count, 1)
            self.assertEqual(item.state, "completed")

    def test_final_xml_op_and_nordea(self):
        from types import SimpleNamespace

        from lxml import etree

        for bank, bic in (("osuuspankki", "OKOYFIHH"), ("nordea", "NDEAFIHH")):
            conn = SimpleNamespace(
                company_id=self.conn.company_id,
                journal_id=self.conn.journal_id,
                bank=bank,
                iban=self.conn.iban,
            )
            self.conn.journal_id.bank_account_id.bank_id.bic = bic
            config = {"agreement": "1" * 10, "customer": "2" * 10}
            xml, _, _ = sepa.render(
                self.order, conn, config, "a" * 32, "2026-01-01T09:00:00+00:00", fields.Date.today()
            )
            tree = etree.fromstring(xml)
            self.assertEqual(
                tree.findtext(".//Dbtr/Id/OrgId/Othr/Id", namespaces=sepa.P), config["agreement"]
            )
            self.assertEqual(
                tree.findtext(".//Dbtr/Id/OrgId/Othr/SchmeNm/Cd", namespaces=sepa.P), "BANK"
            )
            if bank == "nordea":
                self.assertEqual(
                    tree.findtext(".//InitgPty/Id/OrgId/Othr/SchmeNm/Cd", namespaces=sepa.P), "CUST"
                )
                self.assertEqual(
                    tree.findtext(".//InitgPty/Id/OrgId/Othr/Id", namespaces=sepa.P),
                    config["customer"],
                )
            self.conn.journal_id.bank_account_id.bank_id.bic = "DABAFIHH"
            with self.assertRaises(Hold):
                sepa.render(
                    self.order,
                    conn,
                    config,
                    "b" * 32,
                    "2026-01-01T09:00:00+00:00",
                    fields.Date.today(),
                )

    def test_receipt_is_not_an_execution_report(self):
        item = self.attempted().sudo()
        content = base64.b64encode(b"example-bank-reference")
        item._receipt({"ResponseCode": "00", "Content": content.decode()})
        self.assertEqual(item.state, "sent")
        self.assertEqual(item.receipt, content)
        self.assertFalse(item.reports)
        item._apply(self.conn, "later", self.report(item))
        self.assertEqual(item.state, "completed")

    def test_ambiguous_inline_report_preserves_evidence(self):
        item = self.attempted().sudo()
        content = base64.b64encode(self.report(item).replace(item.message.encode(), b"different"))
        item._receipt({"ResponseCode": "00", "Content": content.decode()})
        self.assertEqual(item.state, "review")
        self.assertEqual(item.receipt, content)
        self.assertFalse(item.reports)

    def test_denied_collection_and_wrong_profile_preserve_state(self):
        item = self.attempted()
        with patch.object(gateway, "client_for") as make:
            client = make.return_value
            client.list_files.return_value = {"data": {"ResponseCode": "01"}}
            item.action_feedback()
            self.assertIn("Access refused", item.last_check)
            self.assertEqual(item.state, "sent")
            with patch.object(
                gateway, "read_profile", return_value={"data": {"company": "Changed"}}
            ):
                item.action_feedback()
            self.assertEqual(client.list_files.call_count, 1)
            self.assertIn("account changed", item.last_check)
            self.assertFalse(item.reports)

    def test_vendor_bill_accounting_is_manual(self):
        invoice = self.env["account.move"].create(
            {
                "move_type": "in_invoice",
                "partner_id": self.target.partner_id.id,
                "ref": "Domestic supplier",
                "payment_mode_id": self.mode.id,
                "invoice_date": fields.Date.today(),
                "partner_bank_id": self.target.id,
                "invoice_line_ids": [
                    Command.create(
                        {
                            "name": "Service",
                            "quantity": 1,
                            "account_id": self.company_data["default_account_expense"].id,
                            "price_unit": 23.45,
                            "tax_ids": [Command.clear()],
                        }
                    )
                ],
            }
        )
        invoice.action_post()
        action = invoice.create_account_payment_line()
        self.order = self.env["account.payment.order"].browse(action["res_id"])
        self.order.write(
            {"date_prefered": "fixed", "date_scheduled": fields.Date.today() + timedelta(days=2)}
        )
        self.order.draft2open()
        item = self.attempted()
        item.sudo()._apply(self.conn, "bank-report", self.report(item))
        self.assertEqual(invoice.payment_state, "not_paid")
        self.assertEqual(self.order.payment_ids.state, "draft")
        item.action_post()
        self.assertEqual(self.order.state, "uploaded")
        self.assertIn(invoice.payment_state, ("in_payment", "paid"))
        self.assertIn("Match the bank statement", item.next_step)
