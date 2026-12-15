# SPDX-License-Identifier: AGPL-3.0-or-later
import json

from odoo.tests import TransactionCase, tagged

from ..models.connection import bill


@tagged("post_install", "-at_install")
class TestBills(TransactionCase):
    def invoice(self):
        return {
            "id": "cd5001a2-c382-4207-a6fc-e46b8e3b4e14",
            "number": "42",
            "date": "2026-08-10",
            "date_due": "2026-08-14",
            "sum": 100,
            "sum_tax": 125.50,
            "reference": "8700042001",
            "currency": "EUR",
            "status": "DELIVERED",
            "sender": {"country": "FI", "bid": "A"},
            "recipient": {"country": "FI", "bid": "B"},
        }

    def test_exact_finnish_bill(self):
        item = self.invoice()
        self.assertEqual(
            bill(json.dumps(item).encode())[4:], (10000, 12550, "8700042001", "A", "B")
        )
        for changes in [
            {"currency": "SEK"},
            {"status": "PENDING"},
            {"sum": 0},
            {"sum_tax": 99},
            {"sum_tax": 125.501},
            {"date_due": "2026-08-09"},
            {"number": "  "},
            {"reference": "1231"},
            {"sender": {"country": "SE", "bid": "A"}},
            {"id": "bad"},
        ]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                bill(json.dumps(dict(item, **changes)).encode())

    def test_credit_without_payment_details(self):
        doc = dict(self.invoice(), sum=-100, sum_tax=-125.50)
        self.assertEqual(bill(json.dumps(doc).encode())[4:6], (-10000, -12550))
        del doc["reference"], doc["date_due"]
        parsed = bill(json.dumps(doc).encode())
        self.assertEqual(parsed[2], parsed[3])
        self.assertFalse(parsed[6])

    def test_reject_ambiguous_credit(self):
        for net, gross in [
            (-100, 125.5),
            (100, -125.5),
            (-100, -99),
            (-100, 0),
            (0, -5),
            (-100, -101.123),
        ]:
            with self.subTest(net=net, gross=gross), self.assertRaises(ValueError):
                bill(json.dumps(dict(self.invoice(), sum=net, sum_tax=gross)).encode())

    def test_peppol_vat_identifiers(self):
        doc = self.invoice()
        doc["sender"]["bid"] = "FI12345671"
        doc["recipient"]["bid"] = "FI23456780"
        self.assertEqual(bill(json.dumps(doc).encode())[-2:], ("1234567-1", "2345678-0"))
        for other in ("FI1234567", "SE12345671", "FI12345671X", "SIM-SELLER", "1234567-1"):
            doc["sender"]["bid"] = other
            self.assertEqual(bill(json.dumps(doc).encode())[-2], other)
        doc["sender"]["bid"] = True
        with self.assertRaises(ValueError):
            bill(json.dumps(doc).encode())

    def test_internal_summary_preserves_distinct_long_ubl_ids(self):
        prefix = "12345678901234567890"
        item = dict(self.invoice(), origin="INTERNAL", source_format="PEPPOLBIS30", number=prefix)

        def parse(full_id, **override):
            xml = (
                '<Invoice xmlns:b="urn:oasis:names:specification:ubl:schema:xsd:'
                f'CommonBasicComponents-2"><b:ID>{full_id}</b:ID></Invoice>'
            )
            return bill(json.dumps(dict(item, **override)).encode(), xml.encode())[1]

        for suffix in ("", "A", "B", "x" * 108):
            self.assertEqual(parse(prefix + suffix), prefix + suffix)
        for bad in ("A" + prefix, prefix[:-1], prefix + " ", prefix + "x" * 109):
            with self.assertRaises(ValueError):
                parse(bad)
        self.assertEqual(parse(prefix + "1", origin="OTHER"), prefix)
        self.assertEqual(parse(prefix + "1", source_format="OTHER"), prefix)
        self.assertEqual(parse(prefix + "1", number=prefix[:19]), prefix[:19])
        self.assertEqual(bill(json.dumps(item).encode())[1], prefix)
