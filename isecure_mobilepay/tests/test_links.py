# SPDX-License-Identifier: AGPL-3.0-or-later
from unittest.mock import Mock, patch

from odoo import Command, fields
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged
from requests import Timeout

from .. import controllers
from ..models import epayment as api

wire = api.call
profile = api.profile
URL = "https://landing.vipps.no?token=test"
REF = "OD" + "9" * 32


def eur(n):
    return {"currency": "EUR", "value": n}


def payment(captured=0, refunded=0, cancelled=0):
    return {
        "paymentMethod": {"type": "WALLET"},
        "amount": eur(1055),
        "reference": REF,
        "state": "AUTHORIZED",
        "aggregate": {
            "authorizedAmount": eur(1055),
            "capturedAmount": eur(captured),
            "refundedAmount": eur(refunded),
            "cancelledAmount": eur(cancelled),
        },
    }


@tagged("post_install", "-at_install")
class TestLinks(AccountTestInvoicingCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.company.currency_id = cls.env.ref("base.EUR")
        journal = cls.env["account.journal"].create(
            {"name": "Wallet", "type": "general", "code": "WALL"}
        )
        conn = cls.env["isecure.bank.connection"].create(
            {
                "bank": "mobilepay",
                "journal_id": journal.id,
                "profile": "test_wallet",
                "start_date": "2020-01-01",
                "enabled": True,
            }
        )

        def asset(code):
            return (
                cls.env["account.account"]
                .create(
                    {
                        "name": code,
                        "code": code,
                        "account_type": "asset_current",
                        "reconcile": True,
                    }
                )
                .id
            )

        cls.source = cls.env["isecure.mobilepay.source"].create(
            {
                "connection_id": conn.id,
                "journal_id": journal.id,
                "enabled": True,
                "ledger_ids_text": "90000421",
                "receipts_id": asset("231011"),
                "clearing_id": asset("231012"),
                "fee_id": cls.company_data["default_account_expense"].id,
                "links_enabled": True,
                "merchant_serial": "123456",
            }
        )

    def setUp(self):
        super().setUp()
        self.startPatcher(patch.object(api, "profile", return_value={}))
        self.call = self.startPatcher(patch.object(api, "call"))
        self.invoice = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": self.partner_a.id,
                "invoice_date": fields.Date.today(),
                "invoice_line_ids": [
                    Command.create(
                        {
                            "name": "Service",
                            "price_unit": 10.55,
                            "tax_ids": [Command.clear()],
                            "account_id": self.company_data[
                                "default_account_revenue"
                            ].id,
                        }
                    )
                ],
            }
        )

    def link(self):
        self.invoice.action_post()
        return self.env["isecure.mobilepay.link"].browse(
            self.invoice.action_isecure_mobilepay()["res_id"]
        )

    def test_receipt_refund_and_replay(self):
        row = self.link()
        self.call.side_effect = [
            ("open", URL),
            ("authorized", False),
            ("captured", False),
            ("captured", False),
            ("refunded", False),
        ]
        row.action_issue()
        self.assertEqual(self.invoice.action_isecure_mobilepay()["res_id"], row.id)
        self.assertEqual(row.amount_cents, 1055)
        with self.assertRaises(UserError):
            row.action_issue()
        for _ in range(2):
            response = controllers.MobilePayReturn().returned(
                state="CAPTURED", reference=row.reference
            )
            self.assertEqual(response.status_code, 200)
            self.assertNotIn(row.reference, response.get_data(as_text=True))
        self.assertEqual(row.state, "open")
        self.assertEqual(self.call.call_count, 1)
        row.action_check()
        row.action_capture()
        with self.assertRaises(UserError):
            row.action_capture()
        self.assertEqual(self.invoice.amount_residual, 10.55)
        row.action_record()
        row.action_record()
        self.assertEqual(self.invoice.amount_residual, 0)
        self.assertEqual(
            row.booking_id.line_ids.filtered(
                lambda l: l.account_id == self.source.receipts_id
            ).balance,
            10.55,
        )
        row.action_refund()
        row.action_record()
        row.action_record()
        self.assertEqual(row.reversal_id.state, "posted")
        self.assertEqual(self.invoice.amount_residual, 10.55)
        self.assertEqual(self.call.call_count, 5)

    def test_unknown_capture_only_checks_status(self):
        row = self.link()
        self.call.side_effect = [
            ("open", URL),
            ("authorized", False),
            Timeout(),
            ("authorized", False),
            ("captured", False),
            ("review", False),
        ]
        row.action_issue()
        row.action_check()
        self.assertFalse(row.action_capture())
        row.action_check()
        self.assertEqual(row.pending, "capture")
        with self.assertRaises(UserError):
            row.action_capture()
        row.action_check()
        self.assertFalse(row.pending)
        row.action_record()
        self.assertFalse(row.booking_id)
        self.assertEqual(row.state, "review")

    def test_expiry_cancel_and_lost_link(self):
        row = self.link()
        self.call.side_effect = [
            Timeout(),
            ("open", URL),
            ("expired", False),
            ("open", URL),
            ("cancelled", False),
        ]
        row.action_issue()
        self.assertEqual(row.state, "unknown")
        row.action_check()
        self.assertEqual(row.checkout_url, URL)
        row.action_check()
        self.assertFalse(row.checkout_url)
        next_row = row.browse(self.invoice.action_isecure_mobilepay()["res_id"])
        self.assertNotEqual(row.reference, next_row.reference)
        next_row.action_issue()
        next_row.action_cancel()
        next_row.action_check()
        self.assertEqual(next_row.state, "cancelled")

    def test_block_draft_direct_edit_wrong_merchant_and_changed_balance(self):
        with self.assertRaises(UserError):
            self.invoice.action_isecure_mobilepay()
        row = self.link()
        with self.assertRaises(AccessError):
            row.write({"state": "captured"})
        self.source.merchant_serial = "444444"
        with self.assertRaises(UserError):
            row.action_issue()
        self.source.merchant_serial = "123456"
        self.invoice.button_draft()
        with self.assertRaises(UserError):
            row.action_issue()
        self.call.assert_not_called()

    def test_provider_contract(self):
        self.assertEqual(api.status(payment(1055, 1), REF, 1055), "review")
        self.assertEqual(api.status(payment(1054), REF, 1055), "review")
        self.assertEqual(api.status(payment(cancelled=1055), REF, 1055), "cancelled")
        for obj in [
            payment(1056),
            payment(0, 1),
            payment(1, 0, 1055),
            dict(payment(), amount=eur(True)),
            dict(payment(), reference="x"),
            dict(payment(), amount={"currency": "NOK", "value": 1055}),
            dict(payment(), state="CREATED"),
        ]:
            with self.assertRaises(ValueError):
                api.status(obj, REF, 1055)
        for url in [
            "https://landing.vipps.no.example/",
            "http://landing.vipps.no/",
            "https://landing.vipps.no@bad.invalid",
            "javascript:alert()",
        ]:
            with self.assertRaises(ValueError):
                api.link(url)

    def test_wire_capture(self):
        with patch.object(api.requests, "Session") as session:
            send = session.return_value.__enter__.return_value.request
            send.side_effect = [
                Mock(status_code=200, content=b"{}", json=Mock(return_value=body))
                for body in [{"access_token": "test"}, payment(), {}, payment(1055)]
            ]
            result = wire(
                dict(client_id="a", client_secret="b", subscription_key="c"),
                "test",
                "123456",
                REF,
                1055,
                "capture",
            )
            self.assertEqual(result, ("captured", False))
            self.assertEqual(
                [c.args[0] for c in send.call_args_list], ["POST", "GET", "POST", "GET"]
            )
            capture = send.call_args_list[2]
            self.assertEqual(
                capture.args[1],
                "https://apitest.vipps.no/epayment/v1/payments/" + REF + "/capture",
            )
            self.assertEqual(
                capture.kwargs["headers"]["Idempotency-Key"], REF + "-capture"
            )
            self.assertEqual(capture.kwargs["json"], {"modificationAmount": eur(1055)})
            self.assertFalse(capture.kwargs["allow_redirects"])

    def test_existing_request_does_not_follow_changed_balance(self):
        row = self.link()
        self.invoice.button_draft()
        self.invoice.invoice_line_ids.price_unit = 11.11
        self.invoice.action_post()
        with self.assertRaises(UserError):
            row.action_issue()
        row.action_discard()
        replacement = row.browse(self.invoice.action_isecure_mobilepay()["res_id"])
        self.assertEqual(replacement.amount_cents, 1111)
        self.assertNotEqual(row.reference, replacement.reference)
        self.call.assert_not_called()

    def test_wire_create_and_already_captured(self):
        config = {
            "client_id": "test",
            "client_secret": "synthetic",
            "subscription_key": "synthetic",
            "return_origin": "https://odoo.example",
        }
        with patch.object(api.requests, "Session") as sessions:
            send = sessions.return_value.__enter__.return_value.request
            send.side_effect = [
                Mock(status_code=200, content=b"{}", json=Mock(return_value=body))
                for body in [
                    {"access_token": "one"},
                    {"reference": REF, "redirectUrl": URL},
                    {"access_token": "two"},
                    payment(1055),
                ]
            ]
            self.assertEqual(
                wire(config, "test", "123456", REF, 1055, "create"), ("open", URL)
            )
            body = send.call_args.kwargs["json"]
            self.assertEqual(
                body["returnUrl"], "https://odoo.example/isecure/mobilepay/return"
            )
            self.assertEqual(body["amount"], eur(1055))
            self.assertEqual(
                wire(config, "test", "123456", REF, 1055, "capture"),
                ("captured", False),
            )
            self.assertEqual(send.call_count, 4)
            self.assertEqual(send.call_args.args[0], "GET")

    def test_profile_test_db_and_live_switches(self):
        import os
        import tempfile
        from pathlib import Path

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"ISECURE_MOBILEPAY_DIR": tmp}, clear=True),
        ):
            for mode in ("live", "test"):
                file = Path(tmp) / f"demo-1-123456-{mode}.json"
                file.write_text(
                    '{"client_id":"id","client_secret":"fake","subscription_key":"key","return_origin":"https://shop.example"}'
                )
                file.chmod(0o600)
                with self.assertRaises(ValueError):
                    profile("demo", 1, "123456", mode)
            os.environ["ISECURE_MOBILEPAY_TEST_DB"] = "demo"
            self.assertEqual(profile("demo", 1, "123456", "test")["client_id"], "id")
            file.chmod(0o644)
            with self.assertRaises(ValueError):
                profile("demo", 1, "123456", "test")

    def test_managed_merchant_credentials_and_stale_tabs(self):
        import os
        import tempfile
        from odoo.addons.isecure_bank_statement.models import gateway, vault

        journal = self.env["account.journal"].create(
            dict(type="general", name="Managed wallet")
        )
        conn = self.env["isecure.bank.connection"].create(
            dict(
                journal_id=journal.id,
                bank="mobilepay",
                profile=vault.PREFIX + "123456789",
                enabled=True,
                start_date="2026-01-01",
            )
        )
        source = self.source.copy(
            dict(
                connection_id=conn.id,
                journal_id=journal.id,
                merchant_serial="123456",
                link_mode="test",
                links_enabled=True,
                enabled=True,
            )
        )
        self.env["ir.config_parameter"].sudo().set_param(
            "web.base.url", "https://example.invalid"
        )
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(
                vault, "tools", type("Tools", (), {"config": {"data_dir": tmp}})
            ),
            patch.dict(os.environ, ISECURE_MOBILEPAY_TEST_DB=self.env.cr.dbname),
        ):
            access = self.env["isecure.data.access"]
            access._replace_access(conn, {k: "demo" for k in gateway.CREDENTIALS})
            view = source.action_merchant_settings()["params"]
            self.assertFalse(view["saved"])
            form = dict(
                revision=view["revision"],
                client_id="test-id",
                client_secret="synthetic-secret",
                subscription_key="fake-key",
            )
            with (
                patch.object(api, "check_access", side_effect=ValueError),
                self.assertRaises(ValueError),
            ):
                source._save_merchant(form)
            self.assertFalse(source.action_merchant_settings()["params"]["saved"])
            with patch.object(api, "check_access") as check:
                source._save_merchant(form)
                check.assert_called_once()
            self.assertEqual(
                source._wallet_profile()["client_secret"], "synthetic-secret"
            )
            self.assertNotIn("synthetic-secret", str(source.action_merchant_settings()))
            self.assertNotIn("synthetic-secret", source._wallet_row().wallet_ciphertext)
            with self.assertRaises(ValueError):
                source._save_merchant(form)
            source.merchant_serial = "123457"
            with self.assertRaises(ValueError):
                source._wallet_profile()
            source.merchant_serial = "123456"
            source._save_merchant(
                dict(
                    revision=source.action_merchant_settings()["params"]["revision"],
                    remove=True,
                )
            )
            self.assertFalse(source.action_merchant_settings()["params"]["saved"])
            self.call.assert_not_called()
