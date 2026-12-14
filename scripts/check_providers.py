"""Disposable Odoo 19 shell test. Read only synthetic File Exchange downloads."""

import json
from base64 import b64encode
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from isecure_client import ISECureClient
from odoo.addons.isecure_bank_statement.models import gateway
from odoo.exceptions import UserError
from odoo.tests import new_test_user
from requests import Response


class Synthetic:
    def __init__(self, path, seed):
        self.by_type = {}
        self.seed = seed
        mapping = {
            "camt.053.001.02": "CAMT",
            "MAVENTA_INVOICE_JSON_V1": "BILLS",
            "MOBILEPAY_FUNDS_JSON_V1": "FUNDS",
            "MOBILEPAY_FEES_JSON_V1": "FEES",
        }
        manifest = json.loads((path / "manifest.json").read_bytes())
        assert manifest["synthetic"] is True and manifest["seed"] == int(seed)
        self.ledgers = set()
        self.expected = {}
        pack = []
        for file in manifest["files"]:
            d = file["descriptor"]
            key = d["FileReference"]
            kind = d["FileType"]
            assert file["path"] == f"{file['bank']}-{key}." + (
                "xml" if file["bank"] == "simulator" else "json"
            )
            body = (path / file["path"]).read_bytes()
            assert sha256(body).hexdigest()[:32] == key
            if kind == "MAVENTA_INVOICE_JSON_V1":
                bill = json.loads(body, parse_float=Decimal)
                self.expected[bill["reference"]] = -Decimal(bill["sum_tax"])
            if kind == "MOBILEPAY_FUNDS_JSON_V1":
                self.ledgers.add(d["ServiceId"])
                for p in json.loads(body)["pages"]:
                    for item in p["items"]:
                        if item["entryType"] == "payout-scheduled":
                            self.expected[item["reference"]] = -Decimal(item["amount"]) / 100
            pack.append(
                {"bank": file["bank"], "descriptor": d, "content": b64encode(body).decode()}
            )
            self.by_type.setdefault("SIM" + seed + mapping[kind], {})[key] = body
        assert len(self.expected) == 19 and sum(map(len, self.by_type.values())) == 200

        raw = json.dumps({"seed": int(seed), "version": 1, "files": pack}).encode()
        self.by_type["SIM" + seed + "PACK"] = {sha256(raw).hexdigest()[:32]: raw}

    def request(self, method, *, url, **options):
        parts = urlsplit(url)
        assert parts.hostname == "ws-api.test.isecure.fi"
        data = {"ResponseCode": "00", "ResponseText": "OK"}
        route = parts.path.split("/")
        if route[2] == "session":
            assert method in ("POST", "DELETE")
            data.update(IdToken="test", AccessToken="test", ApiKey="synthetic", ExpiresIn="3600")
        else:
            assert method == "GET" and route[2:4] == ["files", "simulator"]
            if len(route) == 4:
                kind = parse_qs(parts.query)["FileType"][0]
                data["FileDescriptors"] = [
                    {"FileType": kind, "FileReference": key, "Status": "DLD"}
                    for key in self.by_type[kind]
                ]
            else:
                data["Content"] = b64encode(self.by_type[route[4]][route[5]]).decode()
        r = Response()
        r.status_code = 200
        r._content = json.dumps(data).encode()
        r.reason = "OK"
        return r

    def close(self):
        pass


def check_vat_and_credits(bills, original):
    """Use real Finnish purchase taxes and roll the extra documents back."""
    e = bills.env
    taxes = e["account.tax"]
    reduced = taxes.search(
        [
            ("company_id", "=", e.company.id),
            ("type_tax_use", "=", "purchase"),
            ("amount_type", "=", "percent"),
            ("amount", "=", 13.5),
        ],
        limit=1,
    )
    sales = taxes.search(
        [("company_id", "=", e.company.id), ("type_tax_use", "=", "sale")], limit=1
    )
    assert reduced and sales
    entries = e["isecure.provider.entry"]
    base = json.loads(original)
    with e.cr.savepoint() as transaction:
        for sign, kind, number in [(1, "in_invoice", "MIXED"), (-1, "in_refund", "CREDIT")]:
            doc = dict(
                base,
                number=number,
                sum=sign * 200,
                sum_tax=sign * 239,
                id=f"099d7315-e7b6-485b-b4cd-f60a6e06a00{int(sign > 0)}",
            )
            if sign < 0:
                del doc["reference"], doc["date_due"]
            raw = json.dumps(doc).encode()

            def fetch(raw=raw):
                with patch.object(
                    type(bills), "_downloads", return_value=[("MAVENTA_INVOICE_JSON_V1", raw)]
                ):
                    bills.action_fetch()

            def blocked(doc=doc, number=number, fetch=fetch):
                try:
                    with e.cr.savepoint():
                        fetch()
                except UserError:
                    assert not entries.search_count([("identity", "=", doc["id"])])
                    assert not e["account.move"].search_count([("ref", "=", number)])
                    return
                raise AssertionError("Invalid VAT allocation was accepted")

            blocked()
            row = {
                "source_id": bills.id,
                "supplier_bid": base["sender"]["bid"],
                "number": number,
                "credit": sign < 0,
                "expense_id": bills.expense_id.id,
                "net": 100,
            }
            splits = e["isecure.maventa.allocation"].create(
                [dict(row, tax_id=bills.tax_id.id), dict(row, tax_id=reduced.id, net=99.99)]
            )
            blocked()
            splits[1].net = 100
            splits[1].credit = sign > 0
            blocked()
            splits[1].credit = sign < 0
            splits[1].tax_id = sales
            blocked()
            splits[1].tax_id = reduced
            fetch()
            fetch()
            receipt = entries.search([("identity", "=", doc["id"])])
            move = receipt.move_id
            assert len(receipt) == 1 and receipt.amount == -sign * 239
            assert bool(receipt.payment_ref) == (sign > 0)
            assert move.move_type == kind and move.state == "draft"
            assert (
                len(move.invoice_line_ids) == 2
                and move.amount_tax == 39
                and move.amount_total == 239
            )
            move.action_post()
            assert move.amount_total_signed == -sign * 239
            assert e.company.currency_id.is_zero(sum(move.line_ids.mapped("balance")))
        transaction.rollback()
    print("PASS mixed VAT and credit, rollbacks, replay, posting and balances", flush=True)


def run_case(e, seed, folder):
    session = Synthetic(folder / ("seed-" + seed), seed)
    co = e.company
    journal = e["account.journal"].create(
        {
            "name": "Synthetic Bank",
            "type": "bank",
            "code": "ISB",
            "bank_acc_number": "FI2112345600000785",
        }
    )
    conn = e["isecure.bank.connection"].create(
        {
            "journal_id": journal.id,
            "bank": "simulator",
            "practice_seed": seed,
            "profile": "synthetic",
            "start_date": "2026-08-10",
            "enabled": True,
        }
    )

    def account(code, kind):
        return e["account.account"].create(
            {
                "code": code,
                "name": "Synthetic " + code,
                "account_type": kind,
                "reconcile": kind == "asset_current",
            }
        )

    expense = account("990087", "expense")
    clearing = account("190087", "asset_current")
    receipts = account("190088", "asset_current")
    supplier = e["res.partner"].create(
        {
            "name": "Synthetic Supplier",
            "is_company": True,
            "company_registry": "SIM-SELLER",
            "company_id": co.id,
        }
    )
    tax = e["account.tax"].search(
        [
            ("company_id", "=", co.id),
            ("type_tax_use", "=", "purchase"),
            ("amount", "=", 25.5),
        ],
        limit=1,
    )

    def config(kind):
        return {
            "connection_id": conn.id,
            "auto_match": True,
            "enabled": True,
            "journal_id": e["account.journal"]
            .search([("company_id", "=", co.id), ("type", "=", kind)], limit=1)
            .id,
        }

    bills = e["isecure.maventa.source"].create(
        dict(
            config("purchase"),
            buyer_bid="SIM-BUYER",
            tax_id=tax.id,
            expense_id=expense.id,
        )
    )
    payouts = e["isecure.mobilepay.source"].create(
        dict(
            config("general"),
            ledger_ids_text=",".join(sorted(session.ledgers)),
            fee_id=expense.id,
            clearing_id=clearing.id,
            receipts_id=receipts.id,
        )
    )
    manager = new_test_user(
        e,
        login="fixture-" + seed + "@example.invalid",
        company_id=co.id,
        company_ids=[(6, 0, [co.id])],
        groups="account.group_account_manager,account.group_account_basic",
    )
    conn, bills, payouts = (obj.with_user(manager) for obj in (conn, bills, payouts))
    e = conn.env
    assert not e.su
    profile = {
        "binding": {
            "database": e.cr.dbname,
            "bank": "simulator",
            "company_id": co.id,
            "journal_id": journal.id,
            "iban": conn.iban,
        },
        "data": dict.fromkeys(gateway.CREDENTIALS, "synthetic"),
    }
    profile["data"]["email"] = "synthetic@example.invalid"
    with (
        patch.object(type(conn), "_load_data_profile", return_value=profile),
        patch.object(type(conn), "_get_http_session", return_value=session),
        patch.object(ISECureClient, "_password_request", return_value={}),
    ):
        if seed == "42":
            check_vat_and_credits(bills, next(iter(session.by_type["SIM42BILLS"].values())))
        for _ in range(2):
            bills.action_fetch()
            payouts.action_fetch()
            conn.action_check()
        records = e["isecure.provider.entry"].search([("connection_id", "=", conn.id)])
        moves = records.move_id
        assert len(records) == 88 and len(moves) == 19 and all(m.state == "draft" for m in moves)
        assert len(conn.file_ids) == 28, conn.last_result
        for _ in range(3):
            conn.action_download()
        assert all(f.state in ("ready", "empty") for f in conn.file_ids), [
            (f.state, f.issue) for f in conn.file_ids if f.state not in ("ready", "empty")
        ]
        assert (
            len(moves.filtered(lambda m: m.move_type == "in_invoice" and m.partner_id == supplier))
            == 4
        )
        if seed == "42":

            def rejects(action):
                try:
                    with e.cr.savepoint():
                        action()
                except UserError:
                    return
                raise AssertionError("Expected refusal")

            source = bills if records[0].provider == "maventa" else payouts
            rejects(lambda: source._seen(records[0].identity, "different"))
            rejects(lambda: conn.write({"practice_seed": "1"}))
            rejects(lambda: records[:1].write({"amount": 0}))
            rejects(lambda: bills.write({"connection_id": conn.id}))
            rejects(lambda: bills.with_company(e.ref("base.main_company"))._begin())
            with e.cr.savepoint() as sp:
                payouts.enabled = False
                rejects(payouts._begin)
                sp.rollback()
            with e.cr.savepoint() as sp:
                for f in conn.file_ids.filtered(lambda f: f.state == "ready").sorted(
                    "statement_date"
                ):
                    f.action_import()
                assert len(conn.file_ids.statement_id.line_ids) == 19
                assert not any(conn.file_ids.statement_id.line_ids.mapped("is_reconciled"))
                moves.action_post()
                ent = records.filtered(lambda x: x.provider == "maventa")[0]
                value = ent.amount
                ent.sudo().write({"amount": value + 0.01})
                conn.action_match_providers()
                assert len(conn.file_ids.statement_id.line_ids.filtered("is_reconciled")) == 18
                ent.sudo().write({"amount": value})
                duplicate = ent.sudo().copy({"identity": "duplicate"})
                conn.action_match_providers()
                assert len(conn.file_ids.statement_id.line_ids.filtered("is_reconciled")) == 18
                duplicate.unlink()
                conn.action_match_providers()
                assert len(conn.file_ids.statement_id.line_ids.filtered("is_reconciled")) == 19
                sp.rollback()
            print(
                "PASS draft, changed content, one-cent mismatch, duplicate reference, manual retry",
                flush=True,
            )
        moves.action_post()
        for f in conn.file_ids.filtered(lambda f: f.state == "ready").sorted("statement_date"):
            f.action_import()
            assert f.state == "imported", f.issue
        lines = conn.file_ids.statement_id.line_ids
        assert len(lines) == 19
        actual = {l.isecure_creditor_ref: Decimal(str(l.amount)) for l in lines}
        assert actual == session.expected, (
            len(actual),
            list(actual)[:2],
            lines[:1].unique_import_id,
        )
        assert all(l.is_reconciled for l in lines), [
            (x.amount, x.payment_ref, x.is_reconciled) for x in lines
        ]
        assert all(m.payment_state == "paid" for m in moves if m.move_type == "in_invoice")
        assert all(x.reconciled for x in moves.line_ids if x.account_id == clearing)
        assert (
            sum(
                (
                    Decimal(str(x.balance))
                    for x in e["account.move.line"].search([("account_id", "=", clearing.id)])
                ),
                Decimal(),
            )
            == 0
        )
        assert all(abs(sum(m.line_ids.mapped("balance"))) < 0.001 for m in moves | lines.move_id)
        conn.action_match_providers()
        bills.action_fetch()
        payouts.action_fetch()
        assert e["isecure.provider.entry"].search_count([("connection_id", "=", conn.id)]) == 88
        print(
            "PASS",
            seed,
            "bills 4, payouts 15, booked and reconciled",
            len(lines),
            "net EUR",
            sum(actual.values()),
            flush=True,
        )


def check(env, seeds, folder=Path("/opt/replay")):
    if env.cr.dbname != "ise_provider_test":
        raise RuntimeError("Run only in the disposable provider database")
    co = env["res.company"].search([("name", "=", "Synthetic FI")]) or env["res.company"].create(
        {
            "name": "Synthetic FI",
            "country_id": env.ref("base.fi").id,
            "currency_id": env.ref("base.EUR").id,
        }
    )
    if co.chart_template != "fi":
        env["account.chart.template"].try_loading("fi", co, install_demo=False)
    e = env(context=dict(env.context, allowed_company_ids=[co.id]))
    for seed in seeds:
        with env.cr.savepoint() as sp:
            run_case(e, str(seed), folder)
            sp.rollback()
    env.cr.rollback()
