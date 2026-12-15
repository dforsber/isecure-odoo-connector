# SPDX-License-Identifier: AGPL-3.0-or-later
from unittest.mock import patch

from odoo import Command, fields
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.exceptions import UserError
from odoo.tests import tagged

REF = "8700042001"


@tagged("post_install", "-at_install")
class TestAllocation(AccountTestInvoicingCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.company.currency_id = cls.env.ref("base.EUR")
        cls.journal = (
            cls.env["account.journal"]
            .sudo()
            .create(
                {
                    "name": "Bank",
                    "type": "bank",
                    "code": "BANKX",
                    "bank_acc_number": "FI2112345600000785",
                }
            )
        )
        cls.conn = cls.env["isecure.bank.connection"].create(
            {
                "journal_id": cls.journal.id,
                "profile": "test_bank",
                "start_date": "2020-01-01",
                "enabled": True,
            }
        )
        cls.day = fields.Date.today()

    def bill(self, amount=10.05, partner=None):
        partner = partner or self.partner_a
        move = self.env["account.move"].create(
            {
                "move_type": "in_invoice",
                "invoice_date": self.day,
                "date": self.day,
                "partner_id": partner.id,
                "payment_reference": REF,
                "invoice_line_ids": [
                    Command.create(
                        {
                            "name": "Service",
                            "price_unit": amount,
                            "tax_ids": [Command.clear()],
                            "account_id": self.company_data[
                                "default_account_expense"
                            ].id,
                        }
                    )
                ],
            }
        )
        move.ref = "A" + str(move.id)
        move.action_post()
        return (
            self.env["isecure.provider.entry"]
            .sudo()
            .create(
                {
                    "connection_id": self.conn.id,
                    "identity": move.ref,
                    "digest": "a" * 64,
                    "provider": "maventa",
                    "payment_ref": REF,
                    "amount": -amount,
                    "date": self.day,
                    "summary": move.ref,
                    "partner_id": partner.id,
                    "move_id": move.id,
                    "account_id": partner.property_account_payable_id.id,
                }
            )
            .with_env(self.env)
        )

    def bank(self, amount):
        line = (
            self.env["account.bank.statement.line"]
            .sudo()
            .create(
                {
                    "journal_id": self.journal.id,
                    "date": self.day,
                    "payment_ref": "Transfer",
                    "isecure_creditor_ref": REF,
                    "amount": amount,
                }
            )
        )
        statement = (
            self.env["account.bank.statement"]
            .sudo()
            .create(
                {"journal_id": self.journal.id, "line_ids": [Command.link(line.id)]}
            )
        )
        self.env["isecure.bank.file"].sudo().create(
            {
                "connection_id": self.conn.id,
                "reference": str(line.id),
                "state": "imported",
                "posted_identity": str(line.id),
                "statement_id": statement.id,
            }
        )
        return line.with_env(self.env)

    def wizard(self, line, *parts):
        wizard = self.env["isecure.allocation"].browse(
            self.conn.action_allocate()["res_id"]
        )
        wizard.write(
            {
                "line_id": line.id,
                "explanation": "Supplier remittance 25",
                "part_ids": [
                    Command.create({"entry_id": e.id, "amount": v}) for e, v in parts
                ],
            }
        )
        return wizard

    def test_partial_then_remaining_cent_and_replay(self):
        bill = self.bill()
        first = self.bank(-10.04)
        wizard = self.wizard(first, (bill, 10.04))
        self.conn.action_match_providers()
        self.assertFalse(first.is_reconciled)
        wizard.action_apply()
        self.assertEqual(bill.move_id.amount_residual, 0.01)
        with self.assertRaises(UserError):
            wizard.action_apply()
        self.wizard(self.bank(-0.01), (bill, 0.01)).action_apply()
        self.assertEqual(bill.move_id.amount_residual, 0)

    def test_combined_partial_with_ambiguous_reference(self):
        a, b = self.bill(), self.bill()
        line = self.bank(-10.05)
        self.conn.action_match_providers()
        self.assertFalse(line.is_reconciled)
        wizard = self.wizard(line, (a, 5), (b, 5.05))
        wizard.explanation = False
        with self.assertRaises(UserError):
            wizard.action_apply()
        wizard.explanation = "batch 42"
        wizard.action_apply()
        self.assertTrue(line.is_reconciled)
        self.assertEqual(a.move_id.amount_residual, 5.05)
        self.assertEqual(b.move_id.amount_residual, 5)

    def test_invalid_or_stale_allocations(self):
        a, b = self.bill(), self.bill(partner=self.partner_b)
        line = self.bank(-10.05)
        for parts in [
            [(a, 0)],
            [(a, 10.06)],
            [(a, 10.04)],
            [(a, 5), (a, 5.05)],
            [(a, 5), (b, 5.05)],
            [(a, -1), (b, 11.05)],
        ]:
            with self.assertRaises(UserError):
                self.wizard(line, *parts).action_apply()
        for other, value in [(self.bank(10.05), 10.05), (self.bank(-10.06), 10.06)]:
            with self.assertRaises(UserError):
                self.wizard(other, (a, value)).action_apply()
        a.move_id.ref = "changed"
        with self.assertRaises(UserError):
            self.wizard(line, (a, 10.05)).action_apply()
        self.assertFalse(line.is_reconciled)

    def test_atomic_oca_failure(self):
        a, b = self.bill(), self.bill()
        line = self.bank(-20.10)
        wizard = self.wizard(line, (a, 10.05), (b, 10.05))
        original = type(line).reconcile_bank_line

        def fail(row):
            original(row)
            raise UserError("Injected failure after posting")

        with (
            patch.object(type(line), "reconcile_bank_line", fail),
            self.assertRaisesRegex(UserError, "Injected failure"),
        ):
            wizard.action_apply()
        self.assertFalse(line.is_reconciled)
        self.assertEqual(a.move_id.amount_residual, 10.05)
        self.assertEqual(b.move_id.amount_residual, 10.05)
        wizard.action_apply()
        self.assertTrue(line.is_reconciled)

    def test_payout_partial_and_conflict_hold(self):
        clearing = self.env["account.account"].create(
            {
                "name": "Payouts",
                "code": "232031",
                "account_type": "asset_current",
                "reconcile": True,
            }
        )
        move = self.env["account.move"].create(
            {
                "ref": REF,
                "date": self.day,
                "journal_id": self.company_data["default_journal_misc"].id,
                "line_ids": [
                    Command.create(
                        {"name": "Payout", "account_id": clearing.id, "debit": 125.50}
                    ),
                    Command.create(
                        {
                            "name": "Receipts",
                            "account_id": self.company_data[
                                "default_account_revenue"
                            ].id,
                            "credit": 125.50,
                        }
                    ),
                ],
            }
        )
        move.action_post()
        entry = (
            self.env["isecure.provider.entry"]
            .sudo()
            .create(
                {
                    "connection_id": self.conn.id,
                    "identity": "MP",
                    "digest": "f" * 64,
                    "provider": "mobilepay",
                    "payment_ref": REF,
                    "amount": 125.50,
                    "date": self.day,
                    "move_id": move.id,
                    "account_id": clearing.id,
                }
            )
            .with_env(self.env)
        )
        line = self.bank(120.50)
        self.wizard(line, (entry, 120.50)).action_apply()
        self.assertEqual(
            move.line_ids.filtered(lambda l: l.account_id == clearing).amount_residual,
            5,
        )
        last = self.bank(5)
        self.conn.file_ids.filtered(
            lambda f: f.statement_id == last.statement_id
        ).sudo().conflict_digest = "f" * 64
        with self.assertRaises(UserError):
            self.wizard(last, (entry, 5)).action_apply()
        self.assertFalse(last.is_reconciled)

    def test_ambiguous_single_needs_evidence(self):
        bill = self.bill()
        self.bill()
        line = self.bank(-10.05)
        wizard = self.wizard(line, (bill, 10.05))
        wizard.explanation = "  "
        with self.assertRaises(UserError):
            wizard.action_apply()
        self.assertFalse(line.is_reconciled)

    def test_dedicated_purchase_journal_and_bank(self):
        purchase = self.env["isecure.bank.connection"].create(
            {
                "journal_id": self.company_data["default_journal_purchase"].id,
                "profile": "purchase",
                "bank": "maventa",
                "start_date": "2020-01-01",
                "enabled": True,
            }
        )
        bank = self.env["isecure.bank.connection"].create(
            {
                "journal_id": self.env["account.journal"]
                .sudo()
                .create(
                    {
                        "name": "OP",
                        "code": "OPTX",
                        "type": "bank",
                        "bank_acc_number": "FI4250001510000023",
                    }
                )
                .id,
                "bank": "osuuspankki",
                "profile": "op_test",
                "start_date": "2020-01-01",
                "enabled": True,
            }
        )
        bill = self.bill()
        bill.sudo().connection_id = purchase
        with self.assertRaises(UserError):
            self.wizard(self.bank(-10.05), (bill, 10.05)).action_apply()
        self.conn = bank
        self.journal = bank.journal_id
        self.wizard(self.bank(-10.05), (bill, 10.05)).action_apply()
        self.assertEqual(bill.move_id.amount_residual, 0)
