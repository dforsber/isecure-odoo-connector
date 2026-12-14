# SPDX-License-Identifier: AGPL-3.0-or-later
import json

from odoo.tests import TransactionCase, tagged

from ..models.connection import bill


@tagged("post_install", "-at_install")
class TestBills(TransactionCase):
    def test_exact_finnish_bill(self):
        item = {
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
