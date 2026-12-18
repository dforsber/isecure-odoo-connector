# SPDX-License-Identifier: AGPL-3.0-or-later
import tempfile
from unittest.mock import patch

from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, new_test_user, tagged

from ..models import gateway, vault
from ..models.camt import Hold
from ..models.setup import SIM_IBAN


@tagged("post_install", "-at_install")
class TestSetup(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.company.currency_id = cls.env.ref("base.EUR")
        cls.manager = new_test_user(
            cls.env,
            login="setup-admin",
            groups="account.group_account_manager,account.group_account_basic"
            + (
                ",account_payment_order.group_account_payment"
                if cls.env.ref(
                    "account_payment_order.group_account_payment", raise_if_not_found=False
                )
                else ",base.group_partner_manager"
            ),
        )
        cls.model = cls.env["isecure.bank.connection"].with_user(cls.manager)
        cls.access = cls.env["isecure.data.access"]

    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.patch(vault, "tools", type("Tools", (), {"config": {"data_dir": tmp.name}}))
        self.patch(
            type(self.model), "_setup_channels", lambda self: {"simulator", "maventa", "mobilepay"}
        )
        self.payload = dict(
            company=self.env.company.id,
            bank="simulator",
            journal=0,
            iban=SIM_IBAN,
            start="2026-08-10",
            practice="",
            id=0,
            revision="",
            consent=True,
            data={k: "synthetic-" + k for k in gateway.CREDENTIALS},
        )

    def save(self):
        with patch.object(type(self.model), "_setup_check", return_value=None):
            return self.model.browse(self.model._setup_save(self.payload))

    def test_setup_shows_import_and_bank_account_rights_separately(self):
        manager = new_test_user(
            self.env, login="setup-limited", groups="account.group_account_manager"
        )
        limited = self.env["isecure.bank.connection"].with_user(manager)
        options = limited.setup_options()
        self.assertFalse(options["can_import_statements"])
        self.assertFalse(options["can_create_bank_account"])
        self.assertFalse(options["simulator_new"])
        self.assertTrue(self.model.setup_options()["can_import_statements"])
        self.assertTrue(self.model.setup_options()["can_create_bank_account"])

    def test_existing_simulator_journal_works_without_bank_account_creation(self):
        journal = self.env["account.journal"].create(
            dict(name="Practice only", type="bank", bank_acc_number=SIM_IBAN)
        )
        manager = new_test_user(
            self.env, login="setup-prepared", groups="account.group_account_manager"
        )
        limited = self.env["isecure.bank.connection"].with_user(manager)
        options = limited.setup_options()
        self.assertFalse(options["simulator_new"])
        self.assertIn(journal.id, [j["id"] for j in options["journals"] if j["iban"] == SIM_IBAN])
        with patch.object(type(limited), "_setup_check", return_value=None):
            row = limited.browse(limited._setup_save(dict(self.payload, journal=journal.id)))
        self.assertEqual(row.journal_id, journal)
        self.assertFalse(limited.setup_options()["can_import_statements"])

    def test_roundtrip_reconnect_and_disconnect(self):
        row = self.save()
        self.assertTrue(row.managed and row.enabled)
        self.assertEqual(row.journal_id.bank_account_id.sanitized_acc_number, SIM_IBAN)
        self.assertEqual(gateway.read_profile(row)["data"], self.payload["data"])
        item = self.access.search([("connection_id", "=", row.id)])
        self.assertNotIn("synthetic", item.ciphertext)
        with self.assertRaises(AccessError):
            item.with_user(self.manager).read(["ciphertext"])
        self.assertNotIn("synthetic-", str(self.model.setup_options()))
        self.payload.update(id=row.id, journal=row.journal_id.id, revision="outdated")
        with self.assertRaises(Hold):
            self.save()
        self.payload["revision"] = row._setup_revision()
        self.payload["data"]["password"] = "replacement"
        self.assertEqual(self.save(), row)
        self.assertEqual(gateway.read_profile(row)["data"]["password"], "replacement")
        row.action_disconnect()
        self.assertFalse(row.enabled or item.exists())
        with self.assertRaises(Hold):
            gateway.read_profile(row)

    def test_explicit_consent_active_company_and_data_only(self):
        for changes in (
            {"consent": False},
            {"company": -1},
            {"bank": "nordea"},
            {"iban": "FI00"},
            {"admin": {}},
            {"data": dict(self.payload["data"], token="forbidden")},
        ):
            with self.assertRaises(Hold), self.env.cr.savepoint():
                self.model._setup_save(dict(self.payload, **changes))
        employee = new_test_user(self.env, login="setup-other", groups="base.group_user")
        with self.assertRaises(AccessError):
            self.model.with_user(employee).setup_options()
        with self.assertRaises(AccessError):
            self.model.with_user(employee)._setup_save(self.payload)

    def test_failed_probe_rolls_back_new_journal(self):
        count = self.env["account.journal"].search_count([])
        with patch.object(gateway, "session", side_effect=Hold("Refused")), self.assertRaises(
            Hold
        ), self.env.cr.savepoint():
            self.model._setup_save(self.payload)
        self.assertEqual(self.env["account.journal"].search_count([]), count)
        self.assertFalse(self.access.search_count([]))

    def test_provider_journal_without_bank_or_iban(self):
        for bank, kind in (("maventa", "purchase"), ("mobilepay", "general")):
            j = self.env["account.journal"].create({"name": bank, "type": kind})
            self.payload.update(journal=j.id, bank=bank, iban=False)
            row = self.save()
            self.assertFalse(row.iban)
            self.assertEqual(gateway.read_profile(row)["providers"], [bank])
            with self.assertRaises(UserError):
                row.action_check()
            with self.assertRaises(Hold):
                gateway.client_for(row)
            with self.assertRaises(Hold):
                gateway.client_for(row, provider="mobilepay" if bank == "maventa" else "maventa")

    def test_invalid_key_or_record_is_never_replaced_on_read(self):
        row = self.save()
        item = self.access.search([("connection_id", "=", row.id)])
        item.ciphertext = "tampered"
        with self.assertRaises(Hold):
            gateway.read_profile(row)
        self.assertEqual(item.ciphertext, "tampered")

    def test_registry_and_file_labels(self):
        from stdnum import iban
        from ..banks import BANKS, CAMT

        expected = {
            "nordea",
            "osuuspankki",
            "danskebank",
            "aktia",
            "pop",
            "spankki",
            "sp",
            "omasp",
            "holvi",
            "alandsbanken",
        }
        self.assertEqual(set(BANKS), expected)
        channels = {row["id"]: row for row in self.model.setup_options()["channels"]}
        self.assertEqual(set(channels), expected | {"maventa", "mobilepay", "simulator"})
        self.assertEqual(channels["maventa"]["kind"], "purchase")
        self.assertEqual(channels["mobilepay"]["kind"], "general")
        with patch.object(type(self.model), "_setup_channels", lambda model: expected):
            for i, code in enumerate(sorted(expected), 1):
                with self.subTest(code=code):
                    account = f"{i:014}"
                    number = "FI" + iban.calc_check_digits("FI00" + account) + account
                    j = self.env["account.journal"].create(
                        dict(name=code, type="bank", bank_acc_number=number)
                    )
                    self.payload.update(bank=code, journal=j.id, iban=number)
                    with self.assertRaises(Hold):
                        self.model._setup_save(dict(self.payload, statement_type="pain.001.001.09"))
                    row = self.save()
                    wire = {"sp": "XT", "osuuspankki": CAMT + " TI"}.get(code, CAMT)
                    self.assertEqual(row._statement_kind(), wire)
                    self.assertEqual(channels[code]["enroll"], code != "holvi")
                    self.assertEqual(gateway.read_profile(row)["binding"]["bank"], code)
                    with self.assertRaises(AccessError):
                        row.write({"statement_type": CAMT})
                    self.payload.update(id=row.id, revision=row._setup_revision())
                    with self.assertRaises(Hold):
                        self.model._setup_save(dict(self.payload, statement_type=CAMT))
                    self.assertEqual(self.save()._statement_kind(), wire)
                    row.action_disconnect()
                    self.payload.update(id=0, revision="")

    def test_provider_readiness_and_accounting_handoff(self):
        for provider, kind in (("mobilepay", "general"), ("maventa", "purchase")):
            j = self.env["account.journal"].create(dict(name=provider, type=kind))
            self.payload.update(bank=provider, journal=j.id, iban=False, id=0, revision="")
            with patch.object(gateway, "session") as session:
                check = session.return_value.__enter__.return_value.check_provider_connection
                ok = dict(ResponseCode="00", Ready=True, Environment="production")
                for bad in (
                    None,
                    {},
                    dict(ok, Ready=False),
                    dict(ok, Ready=1),
                    dict(ok, Environment="stage"),
                    dict(ok, ResponseCode="01"),
                ):
                    check.return_value = bad
                    with self.assertRaises(Hold), self.env.cr.savepoint():
                        self.model._setup_save(self.payload)
                    self.assertFalse(self.model.search_count([("journal_id", "=", j.id)]))
                check.return_value = ok
                row = self.model.browse(self.model._setup_save(self.payload))
                check.assert_called_with(provider)
                model = "isecure." + provider + ".source"
                if model in self.env:
                    action = row.action_provider_settings()
                    self.assertEqual(action["res_model"], model)
                    self.assertEqual(action["context"]["default_connection_id"], row.id)
                    self.assertEqual(action["context"]["default_journal_id"], j.id)
                    self.assertFalse(action["res_id"])
                self.payload.update(id=row.id, revision=row._setup_revision())
                check.return_value = dict(ok, Ready=False)
                with self.assertRaises(Hold), self.env.cr.savepoint():
                    self.model._setup_save(
                        dict(self.payload, data=dict(self.payload["data"], name="other"))
                    )
                self.assertEqual(gateway.read_profile(row)["data"], self.payload["data"])
                row.action_disconnect()
                with self.assertRaises(UserError):
                    row.action_provider_settings()
