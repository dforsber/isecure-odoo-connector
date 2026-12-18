# SPDX-License-Identifier: AGPL-3.0-or-later
import base64
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4
from xml.sax.saxutils import escape

from lxml import etree
from odoo import Command, fields
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.addons.isecure_bank_statement.models import gateway
from odoo.addons.isecure_bank_statement.models.camt import Hold
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged
from stdnum import iban

from ..models import feedback, processing, sepa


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
class TestProcessingSession(AccountTestInvoicingCommon):
    def test_simulator_requires_explicit_isolated_identity(self):
        import os
        import isecure_client

        if not hasattr(isecure_client, "ProcessingClient"):
            self.skipTest("Processing requires SDK 2.1")
        conn = SimpleNamespace(bank="simulator")
        profile = {
            "data": {"api_key": "test"},
            "synthetic_processing": {"api_key": "prod", "id_token": "synthetic"},
        }
        with (
            patch.object(isecure_client, "ProcessingClient") as factory,
            patch.dict(os.environ, {"ISECURE_ENABLE_SYNTHETIC_PROCESSING": "no"}),
        ):
            with self.assertRaises(Hold), processing.session(conn, profile):
                self.fail("disabled")
            os.environ["ISECURE_ENABLE_SYNTHETIC_PROCESSING"] = "yes"
            with (
                self.assertRaises(Hold),
                processing.session(conn, dict(profile, data={"api_key": "prod"})),
            ):
                self.fail("cross environment")
            factory.assert_not_called()
            with processing.session(conn, profile) as client:
                self.assertIs(client, factory.return_value)
            factory.assert_called_once_with(api_key="prod", id_token="synthetic")

    def test_live_session_uses_data_channel_only(self):
        import isecure_client

        if not hasattr(isecure_client, "ProcessingClient"):
            self.skipTest("Processing requires SDK 2.1")
        conn = SimpleNamespace(bank="nordea")
        with patch.object(gateway, "session") as login:
            channel = login.return_value.__enter__.return_value
            with processing.session(conn, {}) as client:
                self.assertIs(client, channel.processing.return_value)
            channel.processing.side_effect = isecure_client.ProcessingError("session", 403)
            with self.assertRaises(Hold), processing.session(conn, {}, channel):
                self.fail("denied")
            login.assert_called_once_with(conn, profile={})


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
        self.selected = {"profile_id": str(uuid4()), "profile_revision": "1"}
        self.settings = {"processing": {"unstructured": self.selected}}
        self.startPatcher(patch.object(gateway, "read_profile", return_value=self.settings))
        self.api = self.startPatcher(
            patch.object(processing, "session")
        ).return_value.__enter__.return_value
        self.api.get_profile.return_value = {
            "state": "active",
            "bank_profile_id": "op-c2b-v9-finland-sepa-unstructured",
            "payment_export_profile_id": self.selected["profile_id"],
            "profile_revision": "1",
            "debtor_account_currency": "EUR",
            "debtor_account_identifier": self.conn.iban,
            "debtor_agent_bic": "OKOYFIHH",
        }
        self.api.prepare_file.side_effect = self.export
        self.order = make_order(self.env, self.mode, self.target)

    def export(self, profile, order, *, idempotency_key):
        # Independent service fixture. No OCA renderer or production credentials.
        (transfer,) = order["transfers"]
        amount = transfer["money"]["amount"]
        message = escape(transfer["remittance"]["text_lines"][0])
        body = f"""<Document xmlns="{sepa.P[""]}"><CstmrCdtTrfInitn>
        <GrpHdr><MsgId>{idempotency_key}</MsgId><CreDtTm>2026-01-01T10:00:00Z</CreDtTm>
        <NbOfTxs>1</NbOfTxs><CtrlSum>{amount}</CtrlSum><InitgPty><Nm>Example</Nm></InitgPty></GrpHdr>
        <PmtInf><PmtInfId>PMT-1</PmtInfId><PmtMtd>TRF</PmtMtd><NbOfTxs>1</NbOfTxs>
        <CtrlSum>{amount}</CtrlSum><PmtTpInf><SvcLvl><Cd>SEPA</Cd></SvcLvl></PmtTpInf>
        <ReqdExctnDt><Dt>{order["requested_execution_date"]}</Dt></ReqdExctnDt>
        <Dbtr><Nm>Example</Nm></Dbtr><DbtrAcct><Id><IBAN>{self.conn.iban}</IBAN></Id></DbtrAcct>
        <DbtrAgt><FinInstnId><BICFI>OKOYFIHH</BICFI></FinInstnId></DbtrAgt><ChrgBr>SLEV</ChrgBr>
        <CdtTrfTxInf><PmtId><EndToEndId>{transfer["external_id"]}</EndToEndId></PmtId>
        <Amt><InstdAmt Ccy="EUR">{amount}</InstdAmt></Amt>
        <CdtrAgt><FinInstnId><BICFI>OKOYFIHH</BICFI></FinInstnId></CdtrAgt>
        <Cdtr><Nm>Test Supplier</Nm></Cdtr><CdtrAcct><Id><IBAN>{self.target.sanitized_acc_number}</IBAN></Id></CdtrAcct>
        <RmtInf><Ustrd>{message}</Ustrd></RmtInf></CdtTrfTxInf></PmtInf></CstmrCdtTrfInitn></Document>""".encode()
        self.original = body
        return SimpleNamespace(
            content=body,
            artifact_id=str(uuid4()),
            digest="sha256:" + sepa.digest(body),
            order_id=str(uuid4()),
            order_revision_id=str(uuid4()),
            profile_id=profile["payment_export_profile_id"],
            profile_revision=profile["profile_revision"],
        )

    def prepare(self):
        action = self.order.action_isecure_prepare()
        return self.env["isecure.payment"].browse(action["res_id"])

    def test_generate_and_freeze(self):
        file = self.prepare()
        self.assertEqual(self.prepare(), file)
        self.assertEqual(file.processing_profile_id, self.selected["profile_id"])
        self.assertEqual(base64.b64decode(file.payload), self.original)
        self.api.prepare_file.assert_called_once()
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
        key = etree.fromstring(base64.b64decode(file.payload)).findtext(
            ".//EndToEndId", namespaces=sepa.P
        )
        return f"""<Document xmlns="{sepa.S[""]}"><CstmrPmtStsRpt>
        <GrpHdr><MsgId>REPORT</MsgId></GrpHdr>
        <OrgnlGrpInfAndSts><OrgnlMsgId>{file.message}</OrgnlMsgId>
        <OrgnlMsgNmId>{sepa.PAIN}</OrgnlMsgNmId><OrgnlNbOfTxs>1</OrgnlNbOfTxs>
        <GrpSts>{status}</GrpSts></OrgnlGrpInfAndSts>
        <OrgnlPmtInfAndSts><OrgnlPmtInfId>{batch or "PMT-1"}</OrgnlPmtInfId>
        <PmtInfSts>{status}</PmtInfSts><TxInfAndSts>
        <OrgnlEndToEndId>{key}</OrgnlEndToEndId><TxSts>{tx}</TxSts>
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

    def test_feedback_echoed_instruction_only_when_original_omitted(self):
        item = self.attempted()
        payload = base64.b64decode(item.payload)
        report = self.report(item)
        key = etree.fromstring(payload).findtext(".//EndToEndId", namespaces=sepa.P).encode()

        def with_instruction(value):
            return feedback.parse(
                report.replace(
                    b"<OrgnlEndToEndId>",
                    b"<OrgnlInstrId>" + value + b"</OrgnlInstrId><OrgnlEndToEndId>",
                )
            )[1]

        with self.assertRaises(Hold):
            feedback.evaluate(with_instruction(b"unrelated"), payload)
        explicit = payload.replace(b"<EndToEndId>", b"<InstrId>different</InstrId><EndToEndId>")
        with self.assertRaises(Hold):
            feedback.evaluate(with_instruction(key), explicit)
        self.assertEqual(
            feedback.evaluate(with_instruction(b"different"), explicit)[0], "completed"
        )
        self.assertEqual(feedback.evaluate(with_instruction(key), payload)[0], "completed")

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
        self.target.partner_id.street = False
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
            {
                "ISECURE_ENABLE_PAYMENT_UPLOADS": "yes",
                "ISECURE_ENABLE_PRODUCTION": "yes",
            },
        ):
            route = {"payments": {"upload": sepa.PAIN, "feedback": sepa.STATUS}}
            for bank in ("osuuspankki", "nordea"):
                self.assertEqual(sepa.route(bank, route), route["payments"])
            with self.assertRaises(Hold):
                sepa.route("unknown", route)
            with self.assertRaises(Hold):
                sepa.route("nordea", {})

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
            pgpy.PGPUID.new("Ephemeral Test"),
            usage={KeyFlags.Sign},
            hashes=[HashAlgorithm.SHA256],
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

        missing = re.sub(b"<TxInfAndSts>.*?</TxInfAndSts>", b"", self.report(item), flags=re.DOTALL)
        item.sudo()._apply(self.conn, "missing", missing)
        self.assertEqual(item.state, "pending")
        invalid = self.report(item).replace(b"<OrgnlNbOfTxs>1", b"<OrgnlNbOfTxs>2")
        item.sudo()._apply(self.conn, "wrong-count", invalid)
        self.assertEqual(item.state, "review")

    def test_scheduled_submission_persists_attempt_before_transport_and_never_requeues(self):
        from requests.exceptions import Timeout

        item = self.prepare().sudo()
        item.write({"state": "queued", "approved_by": self.env.uid, "signatures": "test"})
        sequence = []

        def progress(done):
            sequence.append((done, item.state))
            return 60

        def lost(*args, **kwargs):
            self.assertEqual(sequence, [(0, "unknown")])
            self.assertTrue(item.attempted_at)
            raise Timeout()

        with (
            patch.object(type(self.env["ir.cron"]), "_commit_progress", side_effect=progress),
            patch.object(gateway, "client_for") as make,
            patch.object(sepa, "signatures", return_value=["detached"]),
        ):
            client = make.return_value
            client.upload_file_bytes.side_effect = lost
            item._cron_send()
            item._cron_send()
            self.assertEqual(sequence, [(0, "unknown"), (1, "unknown")])
            client.upload_file_bytes.assert_called_once()
            self.assertFalse(item.signatures)
            self.assertEqual(item.state, "unknown")

    def test_inline_feedback_and_idempotent_collection(self):
        item = self.prepare().sudo()
        item.write({"state": "queued", "approved_by": self.env.uid, "signatures": "test"})
        with (
            patch.object(gateway, "client_for") as make,
            patch.object(sepa, "signatures", return_value=["detached"]),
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

    def test_legacy_requires_new_preparation_before_upload(self):
        item = self.prepare()
        item.sudo().source_digest = False
        with self.assertRaisesRegex(UserError, "legacy"):
            item._validate_order()

    def test_oca_xml_version_independent(self):
        self.mode.payment_method_id.pain_version = "pain.001.001.03"
        item = self.prepare()
        self.assertIn(b"pain.001.001.09", base64.b64decode(item.payload))

    def test_profile_and_account_binding(self):
        remote = self.api.get_profile.return_value
        for change in (
            {"state": "revoked"},
            {"profile_revision": "2"},
            {"debtor_account_currency": "USD"},
            {"debtor_account_identifier": self.target.sanitized_acc_number},
            {"debtor_agent_bic": "NDEAFIHH"},
            {"bank_profile_id": "unknown"},
        ):
            with patch.dict(remote, change), self.assertRaises(UserError):
                self.prepare()
        self.api.prepare_file.assert_not_called()
        item = self.prepare()
        self.selected["profile_revision"] = "2"
        with self.assertRaises(UserError):
            item._validate_order()
        self.api.prepare_file.assert_called_once()

    def test_production_profile_rechecked_without_generating_again(self):
        from unittest.mock import Mock

        conn = SimpleNamespace(
            company_id=self.conn.company_id,
            journal_id=self.conn.journal_id,
            bank="osuuspankki",
            iban=self.conn.iban,
        )
        item = SimpleNamespace(
            connection_id=conn,
            order_id=self.order,
            processing_profile_id=self.selected["profile_id"],
            processing_profile_revision="1",
        )
        channel = Mock()
        channel.processing.return_value = self.api
        processing.check_before_upload(item, channel, self.settings, fields.Date.today())
        self.api.get_profile.return_value["state"] = "revoked"
        with self.assertRaises(Hold):
            processing.check_before_upload(item, channel, self.settings, fields.Date.today())
        self.api.prepare_file.assert_not_called()

    def test_artifact_mismatch(self):
        for before, after in (
            (b"Test Supplier", b"Wrong Supplier"),
            (b"Synthetic invoice", b"Different"),
            (b"23.45", b"23.46"),
            (b"E2E-", b"BAD-"),
            (b"EUR", b"USD"),
        ):

            def altered(*args, before=before, after=after, **kwargs):
                good = self.export(*args, **kwargs)
                bad = good.content.replace(before, after)
                good.content = bad
                good.digest = "sha256:" + sepa.digest(bad)
                return good

            self.api.prepare_file.side_effect = altered
            with self.assertRaises(UserError):
                self.prepare()
        self.assertFalse(self.order.isecure_ids)

    def test_processing_failure_reuses_same_key(self):
        self.api.prepare_file.side_effect = Hold("Processing request timed out")
        with self.assertRaises(UserError):
            self.prepare()
        self.assertEqual(self.order.state, "open")
        self.api.prepare_file.side_effect = self.export
        self.prepare()
        first, second = self.api.prepare_file.call_args_list
        self.assertEqual(first, second)

    def test_structured_reference_requires_its_own_profile(self):
        self.order.payment_line_ids.write(
            {"communication_type": "structured", "communication": "RF18 5390 0754 7034"}
        )
        kind, body = processing.source(self.order, self.conn, fields.Date.today())
        self.assertEqual(kind, "creditor-reference")
        self.assertEqual(body["transfers"][0]["remittance"]["reference"], "RF18539007547034")
        with self.assertRaises(UserError):
            self.prepare()
        self.api.get_profile.assert_not_called()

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

    def test_scheduled_feedback_is_read_only_and_respects_disabled_connections(self):
        item = self.attempted()
        with patch.object(gateway, "client_for") as make:
            client = make.return_value
            client.list_files.return_value = {"data": {"ResponseCode": "01"}}
            self.conn.enabled = False
            item._cron_feedback()
            make.assert_not_called()
            self.conn.enabled = True
            item._cron_feedback()
            self.assertTrue(self.conn.feedback_polled_at)
            self.assertIn("Access refused", item.last_check)
            self.assertEqual(item.state, "sent")
            client.upload_file_bytes.assert_not_called()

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
            {
                "date_prefered": "fixed",
                "date_scheduled": fields.Date.today() + timedelta(days=2),
            }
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

    def test_browser_signing_configuration(self):
        from ..models.signing import policy

        good = {"users": {"2": "A" * 40, "3": "B" * 40}, "count": 2, "required": ["2"]}
        self.assertIsNone(policy({}))
        self.assertEqual(policy({"signing": good}), good)
        for override in [
            {"count": True},
            {"count": 0},
            {"count": 3},
            {"required": ["4"]},
            {"users": {"2": "A" * 40, "3": "A" * 40}},
            {"required": ["3", "3"]},
            {"users": {"2": "A" * 8}},
            {"extra": False},
        ]:
            with self.assertRaises(UserError):
                policy({"signing": good | override})

    def test_two_signers_and_required_key(self):
        import pgpy
        from odoo.tests import new_test_user
        from pgpy.constants import HashAlgorithm, KeyFlags, PubKeyAlgorithm

        other = new_test_user(
            self.env,
            login="second-synthetic-signer",
            groups="account.group_account_manager,account_payment_order.group_account_payment,isecure_bank_payment.group_approver",
        )
        keys = []
        for n in range(2):
            key = pgpy.PGPKey.new(PubKeyAlgorithm.RSAEncryptOrSign, 3072)
            key.add_uid(
                pgpy.PGPUID.new("Ephemeral"),
                usage={KeyFlags.Sign},
                hashes=[HashAlgorithm.SHA256],
            )
            keys.append(key)
        uid, second = str(self.env.uid), str(other.id)
        rule = {
            "users": {uid: str(keys[0].fingerprint), second: str(keys[1].fingerprint)},
            "count": 1,
            "required": [second],
        }
        with patch.object(gateway, "read_profile", return_value=self.settings | {"signing": rule}):
            item = self.prepare()
            data = base64.b64decode(item.signing_review()["xml"])
            with patch("odoo.addons.isecure_bank_payment.models.signing.REVIEW_CHUNK", 600):
                first = item.signing_review()
                self.assertGreater(first["parts"], 1)
                parts = [first["xml"]] + [
                    item.signing_part(first["digest"], n) for n in range(1, first["parts"])
                ]
                self.assertEqual(base64.b64decode("".join(parts), validate=True), data)
                for digest, index in [
                    ("changed", 1),
                    (first["digest"], first["parts"]),
                    (first["digest"], -1),
                ]:
                    with self.assertRaises(UserError):
                        item.signing_part(digest, index)

            def approve(actor, k, payload=data):
                actor.sign_payment(item.digest, str(k.sign(payload)), str(k.pubkey))

            with self.assertRaises(UserError):
                item._approve(str(keys[0].sign(data)))
            with self.assertRaises(UserError):
                approve(item, keys[0], data + b"x")
            with self.assertRaises(UserError):
                approve(item, keys[1])
            with self.assertRaises(UserError):
                item.sign_payment("stale", "", "")
            self.assertFalse(item.signing_log)
            approve(item, keys[0])
            self.assertEqual(item.state, "draft")
            with self.assertRaises(UserError):
                approve(item, keys[0])
            with patch.object(gateway, "read_profile", return_value={}):
                with self.assertRaises(UserError):
                    item._approve(str(keys[0].sign(data)))
            approve(item.with_user(other), keys[1])
            self.assertEqual(item.state, "queued")
            self.assertEqual(len(item.signing_log), 2)
            self.assertEqual(len(sepa.signatures(item.sudo().signatures)), 2)
            item.with_user(other)._check_approval()
            with self.assertRaises(UserError):
                approve(item, keys[0])
            other.sudo().active = False
            self.assertFalse(item.sudo()._claim())
            self.assertEqual(item.state, "blocked")

    def test_signing_policy_rotation(self):
        uid = str(self.env.uid)
        policy = {"users": {uid: "A" * 40}, "count": 1, "required": [uid]}
        with patch.object(
            gateway, "read_profile", return_value=self.settings | {"signing": policy}
        ):
            item = self.prepare()
            self.assertTrue(item.browser_signing)
            self.assertEqual(item.signing_review()["fingerprint"], "A" * 40)
        changed = dict(policy, users={uid: "B" * 40})
        with patch.object(
            gateway, "read_profile", return_value=self.settings | {"signing": changed}
        ):
            with self.assertRaises(UserError):
                item.signing_review()
            with self.assertRaises(UserError):
                item.sign_payment(item.digest, "fake", "fake")
            self.assertFalse(item.signing_log)
            # Changing tomorrow's signer cannot block accounting for a past execution.
            self.assertEqual(
                item._validate_order(accounting=True)[1], base64.b64decode(item.payload)
            )

    def test_browser_signer_scope(self):
        from odoo.tests import new_test_user

        other = new_test_user(
            self.env,
            login="unassigned-synthetic-signer",
            groups="account.group_account_manager,account_payment_order.group_account_payment,isecure_bank_payment.group_approver",
        )
        policy = {"users": {str(self.env.uid): "A" * 40}, "count": 1, "required": []}
        with patch.object(
            gateway, "read_profile", return_value=self.settings | {"signing": policy}
        ):
            item = self.prepare()
            identity = item.signing_identity()
            self.assertNotEqual(
                identity["scope"], item.with_user(other).signing_identity()["scope"]
            )
            with self.assertRaises(AccessError):
                item.with_user(other).signing_review()
            with self.assertRaises(AccessError):
                item.with_user(other).sign_payment(item.digest, "fake", "fake")
            self.assertEqual(item.state, "draft")

    def test_all_processing_routes_bind_profile_kind_and_date(self):
        from odoo.addons.isecure_bank_statement.banks import BANKS, PAYMENT_BANKS

        expected = {
            "nordea",
            "osuuspankki",
            "danskebank",
            "sp",
            "omasp",
            "pop",
            "aktia",
            "alandsbanken",
        }
        self.assertEqual(PAYMENT_BANKS, expected)
        today = fields.Date.today()
        remote = self.api.get_profile.return_value
        selected = (remote["payment_export_profile_id"], remote["profile_revision"])
        config = {"payments": dict(upload="credit", feedback="status")}
        with patch.dict(
            "os.environ", ISECURE_ENABLE_PRODUCTION="yes", ISECURE_ENABLE_PAYMENT_UPLOADS="yes"
        ):
            for code in ("spankki", "holvi", "maventa", "mobilepay", "unknown", "shb", "seb"):
                with self.assertRaises(Hold):
                    sepa.route(code, config)
            for code in sorted(expected):
                cap = BANKS[code]
                self.assertEqual(sepa.route(code, config), config["payments"])
                conn = SimpleNamespace(
                    iban=self.conn.iban,
                    bank=code,
                    company_id=self.conn.company_id,
                    journal_id=self.conn.journal_id,
                )
                self.conn.journal_id.bank_account_id.bank_id.bic = cap.bic
                _, body = processing.source(self.order, conn, today)
                address = body["transfers"][0]["creditor"]["postal_address"]
                if code in ("aktia", "pop"):
                    self.assertNotIn("town_name", address)
                    self.assertEqual(address["address_lines"], ["Demo 2", "20100 Turku"])
                else:
                    self.assertEqual(address["town_name"], "Turku")
                dated = code in ("danskebank", "sp", "omasp", "pop", "aktia")
                self.assertEqual(
                    body["options"],
                    [
                        dict(
                            option_type="proposed_submission_date",
                            proposed_submission_date=today.isoformat(),
                        )
                    ]
                    if dated
                    else [],
                )
                for kind in ("unstructured", "creditor-reference"):
                    data = dict(
                        remote,
                        bank_profile_id=cap.profile_id(kind),
                        debtor_agent_bic=cap.bic,
                        debtor_bank_agreement_id="900000123",
                    )
                    if code in ("sp", "omasp"):
                        for wrong in ("too-short!", "123", "12345678/", None):
                            with self.assertRaisesRegex(Hold, "nine-character"):
                                processing.check_profile(
                                    conn, dict(data, debtor_bank_agreement_id=wrong), selected, kind
                                )
                    processing.check_profile(conn, data, selected, kind)
                    for other in expected - {code}:
                        with self.assertRaises(Hold):
                            processing.check_profile(
                                conn,
                                dict(data, bank_profile_id=BANKS[other].profile_id(kind)),
                                selected,
                                kind,
                            )
                    with self.assertRaises(Hold):
                        processing.check_profile(
                            conn, dict(data, xml_namespace="other"), selected, kind
                        )
                    with self.assertRaises(Hold):
                        processing.check_profile(conn, data, selected, "unsupported")

    def test_v3_approval_and_reports_require_original_version_and_identifiers(self):
        item = self.prepare()
        payload = base64.b64decode(item.payload)
        report = self.report(item)
        old = (
            payload.replace(b"pain.001.001.09", b"pain.001.001.03")
            .replace(b"BICFI", b"BIC")
            .replace(b"OKOYFIHH", b"POPFFI22", 1)
            .replace(b"<Dt>", b"")
            .replace(b"</Dt>", b"")
        )
        status = report.replace(b"pain.002.001.10", b"pain.002.001.03").replace(
            b"pain.001.001.09", b"pain.001.001.03"
        )
        today = fields.Date.today()
        _, body = processing.source(self.order, self.conn, today)
        conn = SimpleNamespace(
            bank="pop",
            iban=self.conn.iban,
            journal_id=SimpleNamespace(
                bank_account_id=SimpleNamespace(bank_id=SimpleNamespace(bic="POPFFI22"))
            ),
        )
        self.assertEqual(sepa.verify(old, conn, body, today)[0], item.message)
        with self.assertRaises(Hold):
            sepa.verify(payload, conn, body, today)
        with self.assertRaises(Hold):
            sepa.verify(old, self.conn, body, today)
        tree = feedback.parse(status)[1]
        self.assertEqual(feedback.evaluate(tree, old)[0], "completed")
        with self.assertRaises(Hold):
            feedback.evaluate(tree, payload)
        for bad in (
            status.replace(item.message.encode(), b"other"),
            status.replace(b"23.45", b"23.46"),
            status.replace(b"</OrgnlTxRef>", b"<ReqdExctnDt>1999-01-01</ReqdExctnDt></OrgnlTxRef>"),
            status.replace(b"pain.002.001.03", b"pain.002.001.10"),
            status.replace(b"<TxSts>", b'<TxSts xmlns="urn:other">'),
        ):
            with self.assertRaises(Hold):
                feedback.evaluate(feedback.parse(bad)[1], old)
