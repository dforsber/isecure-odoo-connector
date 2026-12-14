# SPDX-License-Identifier: AGPL-3.0-or-later
import base64
from datetime import date
from unittest.mock import Mock, patch

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import Form, TransactionCase, new_test_user, tagged
from stdnum import iban

from ..models import camt, gateway

# Generate a non-customer IBAN for the isolated ORM database.
IBAN = iban.calc_check_digits("FI00" + "1" * 14)
IBAN = "FI" + IBAN + "1" * 14
DAY = date(2026, 12, 1)


def statement(identifier="statement-1", reference="op-1", account=IBAN, empty=False):
    entry = (
        ""
        if empty
        else f"""
        <Ntry><NtryRef>{reference}</NtryRef><Amt Ccy="EUR">12.34</Amt>
          <CdtDbtInd>DBIT</CdtDbtInd><Sts>BOOK</Sts>
          <BookgDt><DtTm>2026-12-01T22:40:00+02:00</DtTm></BookgDt>
          <NtryDtls><TxDtls><RmtInf><Ustrd>Invoice 42</Ustrd></RmtInf></TxDtls></NtryDtls>
        </Ntry>"""
    )
    return f"""<Document xmlns="{camt.NS}"><BkToCstmrStmt>
      <GrpHdr><MsgId>demo</MsgId></GrpHdr><Stmt><Id>{identifier}</Id>
      <Acct><Id><IBAN>{account}</IBAN></Id><Ccy>EUR</Ccy></Acct>
      <Bal><Tp><CdOrPrtry><Cd>OPBD</Cd></CdOrPrtry></Tp>
        <Amt Ccy="EUR">100.00</Amt><CdtDbtInd>CRDT</CdtDbtInd></Bal>
      <Bal><Tp><CdOrPrtry><Cd>CLBD</Cd></CdOrPrtry></Tp>
        <Amt Ccy="EUR">{"100.00" if empty else "87.66"}</Amt><CdtDbtInd>CRDT</CdtDbtInd>
        <Dt><Dt>2026-12-01</Dt></Dt></Bal>
      {entry}</Stmt></BkToCstmrStmt></Document>""".encode()


@tagged("post_install", "-at_install")
class TestStatements(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.company.currency_id = cls.env.ref("base.EUR")
        cls.journal = cls.env["account.journal"].create(
            {
                "name": "Simulator",
                "code": "SIM",
                "type": "bank",
                "bank_acc_number": IBAN,
            }
        )
        cls.manager = new_test_user(
            cls.env,
            login="reviewer",
            groups="account.group_account_manager,account.group_account_basic",
        )
        cls.conn = (
            cls.env["isecure.bank.connection"]
            .with_user(cls.manager)
            .create(
                {
                    "journal_id": cls.journal.id,
                    "profile": "fixture",
                    "start_date": DAY,
                    "enabled": True,
                }
            )
        )

    def test_connection_form_previews_only_the_selected_journal_iban(self):
        blank = self.env["account.journal"].create(
            {"name": "Unconfigured", "code": "NONE", "type": "bank"}
        )
        form = Form(self.conn.browse())
        self.assertFalse(form.iban)
        form.journal_id = self.journal.with_user(self.manager)
        self.assertEqual(form.iban, IBAN)
        form.journal_id = blank.with_user(self.manager)
        self.assertFalse(form.iban)
        form.journal_id = self.journal.with_user(self.manager)
        self.assertEqual(form.iban, IBAN)
        form.journal_id = self.journal.with_user(self.manager).browse()
        self.assertFalse(form.iban)
        with self.assertRaisesRegex(ValidationError, "journal"):
            self.conn.create(
                {"journal_id": blank.id, "iban": IBAN, "profile": "other", "start_date": DAY}
            )

    def test_connection_form_checks_data_profile_locally_before_save(self):
        with (
            patch.object(gateway, "ISECureClient") as client,
            patch.object(gateway, "read_profile") as read,
        ):
            form = Form(self.conn.browse())
            form.journal_id = self.journal.with_user(self.manager)
            self.assertFalse(form.profile_status)
            form.profile = "invalid alias"
            self.assertEqual(form.profile_status, "invalid")
            read.assert_not_called()
            read.side_effect = camt.Hold("Private profile detail")
            form.profile = "unavailable"
            self.assertEqual(form.profile_status, "missing")
            read.side_effect = None
            read.return_value = {"data": {"password": "do-not-display"}}
            form.profile = "fixture"
            self.assertEqual(form.profile_status, "matched")
            form.journal_id = self.journal.with_user(self.manager).browse()
            self.assertFalse(form.profile_status)
            client.assert_not_called()

    def test_server_provider_validates_binding_before_login(self):
        settings = {
            "data": dict.fromkeys(gateway.CREDENTIALS, "synthetic"),
            "binding": {
                "database": self.env.cr.dbname, "company_id": self.conn.company_id.id,
                "journal_id": self.journal.id, "iban": IBAN, "bank": "simulator",
            },
        }
        with (
            patch.object(type(self.conn), "_load_data_profile", return_value=settings) as provider,
            patch.object(gateway, "file_profile") as file_provider,
            patch.object(gateway, "ISECureClient") as client,
        ):
            self.assertEqual(gateway.read_profile(self.conn), settings)
            for key, wrong in (("journal_id", True), ("bank", "nordea"), ("iban", "stale")):
                with patch.dict(settings["binding"], {key: wrong}), self.assertRaises(camt.Hold):
                    gateway.client_for(self.conn)
            provider.side_effect = OSError("private provider details")
            with self.assertRaisesRegex(camt.Hold, "^Data profile unavailable"):
                gateway.client_for(self.conn)
            file_provider.assert_not_called()
            client.assert_not_called()

    def test_journal_snapshot_change_rejected(self):
        with self.assertRaisesRegex(ValidationError, "IBAN changed"):
            self.conn.create(
                {"journal_id": self.journal.id, "iban": "stale", "profile": "other", "start_date": DAY}
            )

    def deliver(self, payload, ref="delivery-1"):
        record = (
            self.env["isecure.bank.file"]
            .create(
                {
                    "connection_id": self.conn.id,
                    "reference": ref,
                }
            )
            .with_user(self.manager)
        )
        record._receive(payload)
        return record

    def test_enlarged_statement_budget(self):
        raw = statement()
        padded = raw.replace(b"<GrpHdr>", b"<!--" + b"x" * (9 * 1024 * 1024) + b"--><GrpHdr>")
        self.assertEqual(len(camt.inspect(padded, IBAN, DAY).entries), 1)
        with self.assertRaises(camt.Hold):
            camt.inspect(b"x" * (camt.MAX_BYTES + 1), IBAN, DAY)

    def test_session_ownership(self):
        client = Mock()
        with patch.object(gateway, "client_for", return_value=client):
            with gateway.session(self.conn) as current:
                self.assertIs(current, client)
            client.logout.assert_called_once()
            client.http_session.close.assert_called_once()

    def test_preview_post_replay(self):
        item = self.deliver(statement())
        self.assertEqual(item.state, "ready", item.issue)
        self.assertFalse(item.statement_id)
        self.assertEqual(base64.b64decode(item.original), statement())
        item.action_import()
        self.assertEqual(item.state, "imported", item.issue)
        st = item.statement_id
        self.assertEqual(st.company_id, self.env.company)
        self.assertEqual(st.journal_id, self.journal)
        self.assertEqual(st.date, DAY)
        self.assertEqual(st.balance_start, 100.0)
        self.assertEqual(st.balance_end_real, 87.66)
        self.assertEqual(st.line_ids.amount, -12.34)
        self.assertEqual(st.line_ids.payment_ref, "Invoice 42")
        self.assertEqual(st.line_ids.date, DAY)
        self.assertFalse(st.line_ids.is_reconciled)
        item.action_import()
        self.assertEqual(item.statement_id, st)
        self.assertEqual(self.deliver(statement(), "second").state, "duplicate")
        repeated = self.deliver(statement("statement-2"), "third")
        repeated.action_import()
        self.assertEqual(repeated.state, "hold")
        self.assertEqual(
            self.env["account.bank.statement.line"].search_count(
                [("journal_id", "=", self.journal.id)]
            ),
            1,
        )

    def test_empty(self):
        item = self.deliver(statement(empty=True))
        self.assertEqual(
            (item.state, item.opening, item.closing, item.line_count), ("empty", 100, 100, 0)
        )
        with self.assertRaises(UserError):
            item.action_import()

    def test_block_ambiguous_data(self):
        data = statement()
        for i, bad in enumerate(
            [
                b"<broken",
                statement(account="FI000"),
                data.replace(b"EUR", b"USD"),
                data.replace(b"87.66", b"87.65"),
                data.replace(b"BOOK", b"PDNG"),
                data.replace(b"053.001.02", b"053.001.08"),
                data.replace(b"<Stmt>", b"<Stmt/><Stmt>"),
                data.replace(b"12.34", b"NaN"),
                data.replace(b"2026-12-01", b"2026-11-30"),
                b'<!DOCTYPE Document [<!ENTITY x "x">]>' + data,
            ]
        ):
            item = self.deliver(bad, str(i))
            self.assertEqual(item.state, "hold", i)
            self.assertFalse(item.original)
            self.assertFalse(item.statement_id)

    def test_changed_reference_keeps_first_original(self):
        item = self.deliver(statement())
        item._receive(statement("changed"))
        self.assertEqual(item.state, "hold")
        self.assertTrue(item.conflict_digest)
        self.assertEqual(base64.b64decode(item.original), statement())
        with self.assertRaises(UserError):
            item.action_import()

    def test_access(self):
        item = self.deliver(statement())
        with self.assertRaises(AccessError):
            item.write({"state": "imported"})
        with self.assertRaises(AccessError):
            self.conn.profile = "other"
        company = self.env["res.company"].create({"name": "Unrelated"})
        outsider = new_test_user(
            self.env,
            login="other",
            groups="account.group_account_manager,account.group_account_basic",
            company_id=company.id,
            company_ids=[(6, 0, [company.id])],
        )
        for user in [outsider, new_test_user(self.env, login="employee", groups="base.group_user")]:
            with self.assertRaises(AccessError):
                item.with_user(user).read(["original"])
            with self.assertRaises(AccessError):
                item.with_user(user).action_import()
            with self.assertRaises(AccessError):
                self.conn.with_user(user).action_check()

    def test_discovery_recovery_and_disable(self):
        client = Mock()
        result = {"ResponseCode": "00", "FileDescriptors": []}
        client.list_files.return_value = {"data": result}
        with patch.object(gateway, "client_for", return_value=client):
            self.conn.action_check()
            self.assertTrue(self.conn.last_check)
            self.assertFalse(self.conn.file_ids)
            result["FileDescriptors"] = [{"FileType": camt.KIND, "FileReference": "demo"}] * 2
            self.conn.action_check()
            self.assertEqual(len(self.conn.file_ids), 1)
            client.download_file_bytes.assert_not_called()
            client.download_file_bytes.side_effect = [
                gateway.RequestException("private-value"),
                statement(),
            ]
            self.conn.action_download()
            self.assertEqual(self.conn.file_ids.state, "pending")
            self.assertNotIn("private-value", self.conn.last_result)
            self.conn.action_check()
            self.conn.action_download()
            self.assertEqual(self.conn.file_ids.state, "ready")
            self.conn.enabled = False
            with self.assertRaises(UserError):
                self.conn.action_check()
            with self.assertRaises(UserError):
                self.conn.file_ids.action_import()
            self.assertEqual(client.download_file_bytes.call_count, 2)

    def test_scheduled_collection_does_not_post_or_download_newly_discovered_files(self):
        client = Mock()
        client.list_files.return_value = {
            "data": {
                "ResponseCode": "00",
                "FileDescriptors": [{"FileType": camt.KIND, "FileReference": "one"}],
            }
        }
        client.download_file_bytes.return_value = statement()
        with patch.object(gateway, "client_for", return_value=client) as factory:
            self.conn._cron_poll()
            factory.assert_not_called()
            self.conn.scheduled = True
            self.conn._cron_poll()
            self.assertEqual(self.conn.file_ids.state, "pending")
            client.download_file_bytes.assert_not_called()
            self.conn._cron_poll()
            client.download_file_bytes.assert_called_once_with(camt.KIND, "one")
            self.assertEqual(self.conn.file_ids.state, "ready")
            self.assertFalse(self.conn.file_ids.statement_id)
            self.assertEqual(factory.call_count, 2)
            self.conn.enabled = False
            self.conn._cron_poll()
            self.assertEqual(factory.call_count, 2)

    def test_bad_profile_cannot_send_credentials(self):
        import json
        import os
        from pathlib import Path
        from tempfile import TemporaryDirectory

        with (
            TemporaryDirectory() as folder,
            patch.dict(os.environ, ISECURE_PROFILES=folder),
            patch.object(type(self.conn), "_load_data_profile", side_effect=lambda: gateway.file_profile("fixture")),
            patch.object(gateway, "ISECureClient") as factory,
        ):
            binding = {
                "database": self.env.cr.dbname,
                "company_id": self.conn.company_id.id,
                "journal_id": self.journal.id,
                "iban": IBAN,
                "bank": "simulator",
            }
            for key in binding:
                Path(folder, "fixture.json").write_text(
                    json.dumps(
                        {
                            "binding": dict(binding, **{key: "wrong"}),
                            "data": {name: "private" for name in gateway.CREDENTIALS},
                        }
                    )
                )
                Path(folder, "fixture.json").chmod(0o600)
                self.conn.action_check()
                self.assertIn("mismatch", self.conn.last_result)
                self.assertNotIn("private", self.conn.last_result)
            factory.assert_not_called()
            Path(folder, "fixture.json").write_text(
                json.dumps(
                    {
                        "binding": binding,
                        "data": {name: "private" for name in gateway.CREDENTIALS},
                    }
                )
            )
            # This test covers the standard HTTP configuration, independently of hosted extensions.
            with patch.object(type(self.conn), "_get_http_session", return_value=None):
                gateway.client_for(self.conn)
            self.assertEqual(factory.call_args.kwargs["mode"], gateway.Mode.DATA)
            self.assertEqual(factory.call_args.kwargs["base_url"], gateway.TEST)

    def test_permission_and_delayed_delivery_are_distinct(self):
        client = Mock()
        with patch.object(gateway, "client_for", return_value=client):
            for code, reason in [("01", "Access refused"), ("24", "not available yet")]:
                client.list_files.return_value = {
                    "data": {"ResponseCode": code, "ResponseText": "private-value"}
                }
                self.conn.action_check()
                self.assertIn(reason, self.conn.last_result)
                self.assertNotIn("private-value", self.conn.last_result)
                self.assertFalse(self.conn.last_check)

    def test_failure_after_create_rolls_back_every_move(self):
        item = self.deliver(statement())
        wizard = type(self.env["account.statement.import"])
        original = wizard._create_bank_statements

        def incomplete(self, values, result):
            original(self, values, result)
            result["notifications"].append("Incomplete import")

        with patch.object(wizard, "_create_bank_statements", incomplete):
            item.action_import()
        self.assertEqual(item.state, "hold")
        for model in ["account.bank.statement.line", "account.bank.statement", "account.move"]:
            self.assertFalse(self.env[model].search_count([("journal_id", "=", self.journal.id)]))

    def test_existing_feed_and_changed_identity(self):
        first = self.deliver(statement())
        self.deliver(statement(reference="other"), "two")
        first.action_import()
        self.assertEqual(first.state, "hold")
        other = self.deliver(statement(identifier="other"), "three")
        self.env["account.bank.statement.line"].create(
            {
                "journal_id": self.journal.id,
                "payment_ref": "Outside connector",
                "amount": -12.34,
                "date": DAY,
            }
        )
        other.action_import()
        self.assertEqual(other.state, "hold")
        self.assertIn("another feed", other.issue)

    def test_recheck_after_import(self):
        item = self.deliver(statement())
        item.action_import()
        st = item.statement_id
        item._receive(statement("changed"))
        self.assertEqual(item.statement_id, st)
        self.assertEqual(item.state, "imported")
        self.assertTrue(item.conflict_digest)
        self.assertEqual(base64.b64decode(item.original), statement())
        self.assertEqual(len(item.statement_id.line_ids), 1)

    def test_live_route_requires_explicit_deployment(self):
        import json
        import os
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace

        with (
            TemporaryDirectory() as folder,
            patch.dict(os.environ, ISECURE_PROFILES=folder, ISECURE_ENABLE_PRODUCTION="no"),
            patch.object(gateway, "ISECureClient") as factory,
        ):
            for bank in ("osuuspankki", "nordea"):
                config = SimpleNamespace(
                    env=self.env,
                    company_id=self.conn.company_id,
                    journal_id=self.journal,
                    iban=IBAN,
                    profile="fixture",
                    bank=bank,
                )
                path = Path(folder, "fixture.json")
                path.write_text(
                    json.dumps(
                        {
                            "binding": {
                                "database": self.env.cr.dbname,
                                "company_id": self.conn.company_id.id,
                                "journal_id": self.journal.id,
                                "iban": IBAN,
                                "bank": bank,
                            },
                            "data": dict.fromkeys(gateway.CREDENTIALS, "synthetic"),
                        }
                    )
                )
                path.chmod(0o600)
                with self.assertRaisesRegex(camt.Hold, "disabled"):
                    gateway.client_for(config)
                factory.assert_not_called()
                with patch.dict(os.environ, ISECURE_ENABLE_PRODUCTION="yes"):
                    gateway.client_for(config)
                self.assertEqual(factory.call_args.kwargs["base_url"], gateway.LIVE)
                self.assertEqual(factory.call_args.kwargs["bank"], bank)
                self.assertEqual(factory.call_args.kwargs["mode"], gateway.Mode.DATA)
                factory.reset_mock()

    def test_only_discovery_can_create_a_queue_item(self):
        client = Mock()
        client.list_files.return_value = {
            "data": {
                "ResponseCode": "00",
                "FileDescriptors": [{"FileType": camt.KIND, "FileReference": "pending"}],
            }
        }
        with patch.object(gateway, "client_for", return_value=client):
            self.conn.with_context(default_state="imported", default_issue="spoofed").action_check()
        self.assertEqual(self.conn.file_ids.state, "pending")
        self.assertFalse(self.conn.file_ids.issue)
        with self.assertRaises(AccessError):
            self.env["isecure.bank.file"].with_user(self.manager).create(
                {"reference": "injected", "connection_id": self.conn.id}
            )
