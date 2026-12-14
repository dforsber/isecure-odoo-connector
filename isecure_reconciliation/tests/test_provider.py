# SPDX-License-Identifier: AGPL-3.0-or-later
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from odoo.addons.isecure_bank_statement.models import gateway
from odoo.tests import TransactionCase, tagged

from ..models.connection import decode, money, reference


@tagged("post_install", "-at_install")
class TestProvider(TransactionCase):
    def test_strict_reference(self):
        self.assertEqual(reference("87 00042 001"), "8700042001")
        self.assertEqual(reference("rf18 5390 0754 7034"), "RF18539007547034")
        for value in (
            False,
            1232,
            "0000",
            "123",
            "8700042000",
            "RF19 5390 0754 7034",
            "SIM-1232",
            "１２３２",
        ):
            self.assertFalse(reference(value))

    def test_amounts(self):
        self.assertEqual(money(Decimal("0.01")), 1)
        for value in (True, 1.005, Decimal("0.001"), Decimal("Infinity"), 10**12):
            with self.assertRaises(ValueError):
                money(value)
        for value in (b'{"sum":1,"sum":2}', b'{"sum":NaN}', b"[]", b"\xff"):
            with self.assertRaises(TypeError if value == b"[]" else ValueError):
                decode(value)

    def test_routes(self):
        settings = {"data": dict.fromkeys(gateway.CREDENTIALS, "fixture")}
        conn = SimpleNamespace(bank="simulator")
        with (
            patch.object(gateway, "ISECureClient") as factory,
            patch.dict(gateway.os.environ, ISECURE_ENABLE_PRODUCTION="yes"),
        ):
            for name in ("maventa", "mobilepay"):
                gateway.client_for(conn, profile=settings, provider=name)
                self.assertEqual(factory.call_args.kwargs["bank"], "simulator")
                self.assertEqual(factory.call_args.kwargs["base_url"], gateway.TEST)
            conn.bank = "nordea"
            with self.assertRaises(gateway.Hold):
                gateway.client_for(conn, profile=settings, provider="maventa")
            settings["providers"] = ["maventa"]
            gateway.client_for(conn, profile=settings, provider="maventa")
            self.assertEqual(factory.call_args.kwargs["bank"], "maventa")
            with self.assertRaises(gateway.Hold):
                gateway.client_for(conn, profile=settings, provider="mobilepay")

    def test_maventa_only_without_live_banking(self):
        conn = SimpleNamespace(bank="nordea")
        settings = {
            "data": dict.fromkeys(gateway.CREDENTIALS, "fixture"),
            "providers": ["maventa", "mobilepay"],
        }
        with (
            patch.object(gateway, "ISECureClient") as factory,
            patch.dict(
                gateway.os.environ,
                ISECURE_ENABLE_PRODUCTION="no",
                ISECURE_ENABLE_MAVENTA_READ="yes",
            ),
        ):
            for provider in [None, "mobilepay"]:
                with self.assertRaises(gateway.Hold):
                    gateway.client_for(conn, profile=settings, provider=provider)
            with patch.dict(settings, providers=[]), self.assertRaises(gateway.Hold):
                gateway.client_for(conn, profile=settings, provider="maventa")
            factory.assert_not_called()
            gateway.client_for(conn, profile=settings, provider="maventa")
            self.assertEqual(factory.call_args.kwargs["bank"], "maventa")
            self.assertEqual(factory.call_args.kwargs["base_url"], gateway.LIVE)
            with (
                patch.dict(gateway.os.environ, ISECURE_ENABLE_MAVENTA_READ="no"),
                self.assertRaises(gateway.Hold),
            ):
                gateway.client_for(conn, profile=settings, provider="maventa")

    def test_scoped_practice_pack(self):
        from base64 import b64encode
        from hashlib import sha256

        from ..models.practice import CONTENTS, unpack

        files = []
        for kind, (bank, count) in CONTENTS.items():
            for n in range(count):
                body = f"{kind}-{n}".encode()
                meta = {
                    "FileType": kind,
                    "FileReference": sha256(body).hexdigest()[:32],
                    "Status": "DLD",
                }
                files.append(
                    {"bank": bank, "descriptor": meta, "content": b64encode(body).decode()}
                )
        doc = {"version": 1, "seed": 42, "files": files}
        self.assertEqual(len(unpack(doc, "42", "maventa")), 4)
        self.assertEqual(len(unpack(doc, "42", "mobilepay")), 168)
        for changes in (
            {"seed": 0},
            {"version": True},
            {"files": files[:-1]},
            {"files": [files[0], *files[:-1]]},
            {"files": [{**files[0], "bank": "mobilepay"}, *files[1:]]},
            {"files": [{**files[0], "content": "YWJj"}, *files[1:]]},
        ):
            with self.assertRaises(ValueError):
                unpack({**doc, **changes}, "42", "maventa")
