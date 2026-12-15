# SPDX-License-Identifier: AGPL-3.0-or-later
import json
from unittest.mock import Mock, patch

from odoo import Command
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged
from requests import Timeout

from ..models import vero

wire = vero.request
profile = vero.profile
END = "2026-01-31"
STAMP = "2026-02-01T10:00:00+02:00"


@tagged("post_install", "-at_install")
class TestReturns(AccountTestInvoicingCommon):
    country_code = "FI"
    chart_template = "fi"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.company.sudo().company_registry = "9999999-2"

    def setUp(self):
        super().setUp()
        self.startPatcher(patch.object(vero, "profile", return_value={}))
        self.send = self.startPatcher(patch.object(vero, "request"))

    def prepare(self, **changes):
        wizard = self.env["isecure.vero.prepare"].create(
            dict({"period_end": END}, **changes)
        )
        return self.env["isecure.vero.return"].browse(wizard.action_prepare()["res_id"])

    def sale(
        self, kind="out_invoice", price=100, tax="tax_dom_sales_goods_25_5", post=True
    ):
        tax = self.env["account.chart.template"].ref(tax)
        move = self.env["account.move"].create(
            {
                "move_type": kind,
                "invoice_date": END,
                "date": END,
                "partner_id": self.partner_a.id,
                "invoice_line_ids": [
                    Command.create(
                        {
                            "name": "Synthetic",
                            "price_unit": price,
                            "tax_ids": [Command.set(tax.ids)],
                            "account_id": self.company_data[
                                "default_account_expense"
                                if kind == "in_invoice"
                                else "default_account_revenue"
                            ].id,
                        }
                    )
                ],
            }
        )
        if post:
            move.action_post()
        return move

    def test_domestic_and_credit(self):
        self.sale()
        self.sale("out_refund", 20)
        self.sale("in_invoice", 50, "tax_dom_purchase_goods_25_5")
        report = self.prepare()
        detail = json.loads(report.payload)["VATDetails"]
        self.assertEqual(detail[vero.SALES]["HighVATRate"], 20.4)
        self.assertEqual(detail[vero.DEDUCTION], 12.75)
        self.assertEqual(report.net, 7.65)

    def periods(self, status="Missing", **changes):
        item = dict(
            Period=END,
            Frequency="VATMON",
            StartDate="2026-01-01",
            EndDate=END,
            Status=status,
        )
        return {"FilingPeriod": [dict(item, **changes)]}

    def filed(self, report):
        values = json.loads(report.payload).get("VATDetails", vero.details({})[0])
        return {
            "Status": "Processed",
            "SubmittedDate": "2026-02-01",
            "VATOnDomesticSales": values[vero.SALES],
            vero.PURCHASES: values[vero.PURCHASES],
            vero.BASES: values[vero.BASES],
            "DeductibleTax": {vero.DEDUCTION: values[vero.DEDUCTION]},
            "TaxPayableOrNegativeTaxThatQualifiesForRefund": report.net,
        }

    def submit(self, report, *responses):
        self.send.reset_mock()
        self.send.side_effect = list(responses)
        report.action_approve()
        report.action_submit()
        self.send.assert_not_called()
        self.assertTrue(report._claim())
        self.assertFalse(report._claim())
        report._send()
        self.assertFalse(report._claim())

    def test_receipt_mismatch_correction_and_duplicate(self):
        self.sale()
        report = self.prepare()
        self.submit(
            report,
            self.periods(),
            dict(UniqueIdentifier="R1", AcceptedTimestamp=STAMP),
            dict(
                self.filed(report), TaxPayableOrNegativeTaxThatQualifiesForRefund=25.51
            ),
            dict(self.filed(report), Status="Being Processed"),
            self.filed(report),
        )
        self.assertEqual(report.receipt_id, "R1")
        self.assertEqual(report.state, "received")
        for state in ("received", "received", "verified"):
            report.action_verify()
            self.assertEqual(report.state, state)
        with self.assertRaises(UserError):
            self.prepare()
        with self.assertRaises(UserError):
            self.prepare(previous_id=report.id, reason="CLC")
        self.sale("out_refund", 10)
        with self.assertRaises(UserError):
            self.prepare(previous_id=report.id)
        replacement = self.prepare(previous_id=report.id, reason="CLC")
        self.submit(
            replacement,
            self.periods("Processed"),
            self.filed(report),
            dict(UniqueIdentifier="R2", AcceptedTimestamp=STAMP),
            self.filed(replacement),
        )
        replacement.action_verify()
        self.assertEqual(replacement.state, "verified")
        self.assertEqual(replacement.net, 22.95)
        self.assertEqual(report.net, 25.5)
        self.assertEqual(
            [x.args[1] for x in self.send.call_args_list],
            [vero.PERIODS, vero.LOOKUP, vero.FILE, vero.LOOKUP],
        )
        payload = self.send.call_args_list[2].args[2]
        self.assertTrue(payload["ReplacementReturn"])
        self.assertEqual(payload["ReplacementReason"], "CLC")
        self.assertNotIn("VATOnCashBasis", payload["VATDetails"])
        self.assertNotIn("VATRelief", payload["VATDetails"])
        with self.assertRaises(UserError):
            self.prepare(previous_id=report.id, reason="LAW")

    def test_ambiguous_submission_only_permits_lookup(self):
        self.sale()
        report = self.prepare()
        self.submit(report, self.periods(), Timeout("sensitive"), self.filed(report))
        self.assertEqual(report.state, "unknown")
        with self.assertRaises(UserError):
            report.action_submit()
        with self.assertRaises(UserError):
            report.action_discard()
        report.action_verify()
        self.assertFalse(report.receipt_id)
        self.assertEqual(report.state, "unknown")
        self.assertNotIn("sensitive", report.issue)
        self.assertEqual(self.send.call_count, 3)

    def test_period_and_customs_must_match(self):
        self.sale()
        report = self.prepare()
        for result in [
            self.periods("Expired"),
            self.periods("Processed"),
            self.periods("Estimated"),
            self.periods(Frequency="VATQTR"),
            self.periods(CustomsComparisonDataOnImportsOfGoods=0.01),
            {"FilingPeriod": []},
            {"FilingPeriod": self.periods()["FilingPeriod"] * 2},
            Timeout(),
        ]:
            self.submit(report, result)
            self.assertEqual(report.state, "review")
            self.assertEqual(self.send.call_count, 1)
            self.assertFalse(report.approved_by)

    def test_approval_and_updated_books(self):
        self.sale()
        report = self.prepare()
        with self.assertRaises(AccessError):
            report.write({"state": "verified"})
        with self.assertRaises(UserError):
            report.action_submit()
        report.action_approve()
        self.sale(price=1)
        with self.assertRaises(UserError):
            report.action_submit()
        report.action_discard()
        self.sale(post=False)
        with self.assertRaises(UserError):
            self.prepare()
        self.send.assert_not_called()

    def test_no_activity_rejection_and_malformed_receipt(self):
        for changes in [
            {},
            {"period_end": "2024-12-31"},
            {"frequency": "VATQTR"},
            {"period_end": "2026-01-30"},
        ]:
            with self.assertRaises(UserError):
                self.prepare(**changes)
        report = self.prepare(no_activity=True)
        self.assertNotIn("VATDetails", json.loads(report.payload))
        self.submit(report, self.periods(), vero.Rejected("1103"))
        self.assertEqual(report.state, "rejected")
        self.sale()
        with self.assertRaises(UserError):
            self.prepare(no_activity=True)
        self.submit(
            self.prepare(),
            self.periods(),
            dict(UniqueIdentifier="R", AcceptedTimestamp="bad"),
        )
        self.assertEqual(
            self.env["isecure.vero.return"].search([], limit=1).state, "unknown"
        )

    def test_eu_reverse_charge_and_reduced_rate(self):
        self.sale(tax="tax_dom_sales_goods_13_5")
        self.sale("in_invoice", 100, "tax_eu_purchase_goods_25_5")
        report = self.prepare()
        values = json.loads(report.payload)["VATDetails"]
        self.assertEqual(values[vero.SALES]["MediumVATRate"], 13.5)
        self.assertEqual(values[vero.PURCHASES]["GoodsFromEUMemberStates"], 25.5)
        self.assertEqual(values[vero.BASES]["PurchasesOfGoodsFromEUMemberStates"], 100)
        self.assertEqual(report.net, 13.5)

    def test_quarter_annual_refund_and_overlap(self):
        self.sale("in_invoice", 20, "tax_dom_purchase_goods_25_5")
        quarter = self.prepare(frequency="VATQTR", period_end="2026-03-31")
        self.assertEqual(quarter.net, -5.1)
        self.assertEqual(str(quarter.period_start), "2026-01-01")
        with self.assertRaises(UserError):
            self.prepare()
        quarter.action_discard()
        year = self.prepare(frequency="VATANN", period_end="2026-12-31")
        self.assertEqual(year.period_start, quarter.period_start)
        self.assertEqual(year.net, -5.1)

    def test_test_only_transport(self):
        with self.assertRaises(ValueError):
            profile("not_configured", 1, "9999999-2")
        config = {"cert": ("a", "b"), "software_key": "x" * 40}
        with patch.object(vero.requests, "Session") as session:
            send = session.return_value.__enter__.return_value.post
            send.return_value = Mock(
                status_code=400,
                content=b"{}",
                json=Mock(return_value={"ErrorCode": "1103"}),
            )
            with self.assertRaises(vero.Rejected):
                wire(config, vero.FILE, {})
            self.assertEqual(
                send.call_args.args[0],
                "https://apitest.vero.fi/FIS/Return/SAT/Test/FileVATReturn/v2",
            )
            self.assertEqual(send.call_args.kwargs["cert"], config["cert"])
            self.assertFalse(send.call_args.kwargs["allow_redirects"])
            for code in (201, 302, 403, 429, 500):
                send.return_value.status_code = code
                with self.assertRaises(ValueError):
                    wire(config, vero.FILE, {})
        for bad in [{"fi_305": 50}, {"fi_triangular": 500}, {"fi_340": -321}]:
            with self.assertRaises(ValueError):
                vero.details(bad)

    def test_correction_refuses_changed_prior_on_server(self):
        self.sale()
        report = self.prepare()
        self.submit(
            report,
            self.periods(),
            {"UniqueIdentifier": "abc", "AcceptedTimestamp": STAMP},
            self.filed(report),
        )
        report.action_verify()
        self.sale(price=20)
        correction = self.prepare(previous_id=report.id, reason="LGL")
        self.submit(correction, self.periods("Processed"), self.filed(correction))
        self.assertEqual(correction.state, "review")
        self.assertEqual(self.send.call_count, 2)

    def test_change_after_queue_and_before_dispatch(self):
        self.sale()
        report = self.prepare()
        report.action_approve()
        report.action_submit()
        self.sale(price=3)
        self.assertTrue(report._claim())
        report._send()
        self.send.assert_not_called()
        self.assertEqual(report.state, "review")

    def test_received_amounts_need_every_box(self):
        self.sale()
        report = self.prepare()
        missing = self.filed(report)
        del missing[vero.BASES]["ZeroVATRateTurnover"]
        wrong = self.filed(report)
        wrong["VATOnDomesticSales"]["LowVATRate"] = True
        self.submit(
            report,
            self.periods(),
            {"UniqueIdentifier": "abc", "AcceptedTimestamp": STAMP},
            missing,
            wrong,
        )
        for _ in range(2):
            report.action_verify()
            self.assertEqual(report.state, "received")
