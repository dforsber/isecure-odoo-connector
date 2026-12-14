# SPDX-License-Identifier: AGPL-3.0-or-later
from copy import deepcopy

from odoo.tests import TransactionCase, tagged

from ..models.connection import settlement


def report(rows):
    items = []
    balance = 0
    for kind, psp, ref, n in rows:
        items.append(
            {
                "entryType": kind,
                "pspReference": psp,
                "reference": ref,
                "amount": n,
                "balanceBefore": balance,
                "balanceAfter": balance + n,
                "currency": "EUR",
                "time": "2026-08-10T12:00:00Z",
                "ledgerDate": "2026-08-10",
            }
        )
        balance += n
    return {
        "ledgerDate": "2026-08-10",
        "pages": [{"tryLater": False, "hasMore": False, "items": items}],
    }


@tagged("post_install", "-at_install")
class TestSettlement(TransactionCase):
    def test_offsets_and_partial_refund(self):
        funds = report(
            [
                ("capture", "a", "sale", 10000),
                ("refund", "r", "sale", -2000),
                ("fees-retained", "b", "fees", -150),
                ("payout-scheduled", "p", "8700042001", -7850),
            ]
        )
        fees = report([("capture-fee", "a", "sale", -150), ("fees-retained", "b", "fees", 150)])
        self.assertEqual(settlement(funds, fees)[:5], (10000, 2000, 150, 7850, "8700042001"))
        self.assertEqual(settlement(report([]), report([]))[:4], (0, 0, 0, 0))
        for index, changes in [
            (0, {"currency": "SEK"}),
            (0, {"amount": True}),
            (1, {"balanceAfter": 1}),
            (1, {"reference": "other"}),
            (1, {"pspReference": "a"}),
            (2, {"entryType": "unknown"}),
            (3, {"reference": "1234"}),
            (0, {"time": "2026-08-10T12:00:00"}),
        ]:
            bad = deepcopy(funds)
            bad["pages"][0]["items"][index].update(changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                settlement(bad, fees)
        for changes in [{"tryLater": True}, {"hasMore": True}, {"cursor": "orphan"}]:
            bad = deepcopy(fees)
            bad["pages"][0].update(changes)
            with self.assertRaises(ValueError):
                settlement(funds, bad)
        with self.assertRaises(ValueError):
            settlement(funds, report([]))
        with self.assertRaises(ValueError):
            settlement(
                funds,
                report(
                    [
                        ("capture-fee", "a", "sale", -151),
                        ("fees-retained", "b", "fees", 151),
                    ]
                ),
            )
