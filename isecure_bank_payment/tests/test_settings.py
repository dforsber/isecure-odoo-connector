# SPDX-License-Identifier: AGPL-3.0-or-later
import os
import tempfile
from contextlib import nullcontext
from unittest.mock import patch
from uuid import uuid4

from odoo import Command
from odoo.addons.isecure_bank_statement.models import gateway, vault
from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, new_test_user, tagged

from ..models import processing


@tagged("post_install", "-at_install")
class TestPaymentSetup(TransactionCase):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.patch(vault, "tools", type("Tools", (), {"config": {"data_dir": tmp.name}}))
        self.env.company.currency_id = self.env.ref("base.EUR")
        groups = "account.group_account_manager,account_payment_order.group_account_payment,isecure_bank_payment.group_approver"
        self.owner = new_test_user(
            self.env,
            login="setup-owner",
            groups=groups + ",isecure_bank_payment.group_payment_setup",
        )
        self.other = new_test_user(self.env, login="other-owner", groups=groups)
        bank = self.env["res.bank"].create(dict(name="Test", bic="OKOYFIHH"))
        journal = self.env["account.journal"].create(
            dict(
                type="bank",
                name="Payment setup",
                bank_acc_number="FI1410093000123458",
                bank_id=bank.id,
            )
        )
        self.conn = (
            self.env["isecure.bank.connection"]
            .create(
                dict(
                    journal_id=journal.id,
                    bank="osuuspankki",
                    profile=vault.PREFIX + uuid4().hex,
                    start_date="2026-08-10",
                    enabled=True,
                )
            )
            .with_user(self.owner)
        )
        self.access = self.env["isecure.data.access"]
        self.data = {k: "synthetic-" + k for k in gateway.CREDENTIALS}
        self.access._replace_access(self.conn, self.data)
        self.remote = dict(
            payment_export_profile_id=str(uuid4()),
            profile_revision="3",
            state="active",
            bank_profile_id="op-c2b-v9-finland-sepa-unstructured",
            debtor_account_currency="EUR",
            debtor_account_identifier=self.conn.iban,
            debtor_agent_bic="OKOYFIHH",
        )
        self.patch(processing, "session", lambda *a, **kw: nullcontext(self))
        switches = patch.dict(
            os.environ,
            ISECURE_ENABLE_PRODUCTION="yes",
            ISECURE_ENABLE_PAYMENT_UPLOADS="yes",
            ODOO_TENANT="isecure",
        )
        switches.start()
        self.addCleanup(switches.stop)

    def get_profile(self, key):
        self.assertEqual(key, self.remote["payment_export_profile_id"])
        return self.remote.copy()

    def wizard(self):
        action = self.conn.action_payment_setup()
        record = self.conn.env[action["res_model"]].browse(action["res_id"])
        record.write(
            dict(
                upload="C2B",
                feedback="C2BStatus",
                message_profile=self.remote["payment_export_profile_id"],
                signer_ids=[
                    Command.create(
                        dict(user_id=self.owner.id, fingerprint="ab " * 20, mandatory=True)
                    )
                ],
            )
        )
        return record

    def test_check_does_not_save_and_reopen(self):
        wizard = self.wizard()
        wizard.action_review()
        self.assertNotIn("signing", gateway.read_profile(self.conn))
        self.assertIn("revision 3", wizard.summary)
        wizard.action_apply()
        cfg = gateway.read_profile(self.conn)
        self.assertEqual(cfg["signing"]["users"], {str(self.owner.id): "AB" * 20})
        self.assertEqual(cfg["processing"]["unstructured"]["profile_revision"], "3")
        action = self.conn.action_payment_setup()
        reopened = wizard.browse(action["res_id"])
        self.assertEqual(reopened.message_profile, wizard.message_profile)
        self.assertEqual(reopened.signer_ids.user_id, self.owner)
        self.assertEqual(reopened.feedback, wizard.feedback)

    def test_changed_profile_stale_wizard_and_reconnection(self):
        first, second = self.wizard(), self.wizard()
        first.action_review()
        self.remote["profile_revision"] = "4"
        with self.assertRaises(UserError):
            first.action_apply()
        first.action_review()
        first.action_apply()
        with self.assertRaises(UserError):
            second.action_review()
        self.access._replace_access(self.conn, self.data)
        self.assertNotIn("signing", gateway.read_profile(self.conn))

    def test_profile_account_state_and_revision(self):
        wizard = self.wizard()
        for bad in [
            dict(debtor_account_identifier="FI00"),
            dict(state="revoked"),
            dict(profile_revision="0"),
            dict(debtor_agent_bic="NDEAFIHH"),
            dict(debtor_account_currency="USD"),
            dict(bank_profile_id="nordea-ca-v9-finland-sepa-unstructured"),
        ]:
            with patch.dict(self.remote, bad), self.assertRaises(UserError):
                wizard.action_review()

    def test_permissions_and_approval_policy(self):
        with self.assertRaises(AccessError):
            self.conn.with_user(self.other).action_payment_setup()
        wizard = self.wizard()
        with self.assertRaises(AccessError):
            wizard.with_user(self.other).action_apply()
        with self.assertRaises(UserError):
            wizard.action_apply()
        wizard.count = 2
        with self.assertRaises(UserError):
            wizard.action_review()
        wizard.signer_ids = [Command.create(dict(user_id=self.other.id, fingerprint="AB" * 20))]
        with self.assertRaises(UserError):
            wizard.action_review()
        wizard.signer_ids[-1].fingerprint = "CD" * 20
        wizard.action_review()
        wizard.feedback = "changed"
        with self.assertRaises(UserError):
            wizard.action_apply()
        self.assertNotIn("signing", gateway.read_profile(self.conn))
