"""Offline-only Odoo shell smoke test. Commits synthetic records to a disposable database."""

import base64
import json
from requests import Response
from isecure_client import ISECureClient
import os
from unittest.mock import patch

from odoo import Command, fields
from odoo.addons.isecure_bank_statement.models import gateway
from odoo.addons.isecure_maventa.models.outgoing import _after_commit

if not (
    __debug__
    and env.cr.dbname == "isecure_disposable_invoices"
    and os.getenv("ISECURE_OFFLINE_TEST") == "yes"
):
    raise RuntimeError("Run only in the isolated invoice test database")

company = env.company
company.currency_id = env.ref("base.EUR")
partner = env["res.partner"].create({"name": "Synthetic buyer", "is_company": True})
for party, bid in [(company.partner_id, "1234567-1"), (partner, "2345678-0")]:
    party.write(
        {
            "is_company": True,
            "country_id": env.ref("base.fi").id,
            "street": "Test 1",
            "zip": "00100",
            "city": "Helsinki",
            "company_registry": bid,
            "vat": "FI" + bid.replace("-", ""),
            "peppol_eas": "0216",
            "peppol_endpoint": "0037" + bid.replace("-", ""),
        }
    )
if not company.chart_template:
    env["account.chart.template"].try_loading("fi", company)
bank = env["res.partner.bank"].create(
    {
        "partner_id": company.partner_id.id,
        "acc_number": "FI2112345600000785",
        "allow_out_payment": True,
    }
)
bank.with_user(env.ref("base.user_admin")).allow_out_payment = True
assert bank.allow_out_payment and bank.sanitized_acc_number
journal = env["account.journal"].search([("type", "=", "purchase")], limit=1)
conn = env["isecure.bank.connection"].create(
    {
        "bank": "maventa",
        "journal_id": journal.id,
        "profile": "test_invoices",
        "start_date": "2020-01-01",
        "enabled": True,
    }
)
env["isecure.maventa.source"].create(
    {
        "connection_id": conn.id,
        "enabled": True,
        "allow_sending": True,
        "sender_uuid": "123e4567-e89b-42d3-a456-426614174000",
        "buyer_bid": "1234567-1",
        "journal_id": journal.id,
        "expense_id": env["account.account"].search([("account_type", "=", "expense")], limit=1).id,
        "tax_id": company.account_purchase_tax_id.id,
    }
)
move = env["account.move"].create(
    {
        "partner_id": partner.id,
        "move_type": "out_invoice",
        "invoice_date": fields.Date.today(),
        "partner_bank_id": bank.id,
        "payment_reference": "8700042001",
        "invoice_origin": "Order 12",
        "invoice_line_ids": [
            Command.create(
                {
                    "name": "Service",
                    "quantity": 2,
                    "price_unit": 50,
                    "tax_ids": [Command.set(company.account_sale_tax_id.ids)],
                }
            )
        ],
    }
)
move.partner_bank_id = bank
move.action_post()
delivery = env["isecure.maventa.delivery"].browse(move.action_isecure_maventa()["res_id"])
env.cr.commit()


def reply(**fields):
    response = Response()
    response.status_code = 200
    response._content = json.dumps(dict(ResponseCode="00", ResponseText="OK", **fields)).encode()
    return response


client = ISECureClient(
    company="Test",
    name="A",
    password="synthetic",
    email="a@example.invalid",
    mode="data",
    phone="",
    public_key="",
    base_url="https://example.invalid/v2",
    bank="maventa",
    api_key="synthetic",
)
with (
    patch.object(client, "_password_request", return_value={}),
    patch(
        "requests.post",
        return_value=reply(IdToken="test", AccessToken="test", ApiKey="synthetic", ExpiresIn="3600"),
    ),
):
    client.ensure_data_session()
with (
    patch.dict(os.environ, ISECURE_ENABLE_PRODUCTION="yes", ISECURE_ENABLE_MAVENTA_SEND="yes"),
    patch.object(gateway, "session") as session,
    patch(
        "requests.put", return_value=reply(InvoiceId=delivery.invoice_uuid, Status="PENDING")
    ) as send,
    patch(
        "requests.get", return_value=reply(InvoiceId=delivery.invoice_uuid, Status="DELIVERED")
    ) as check,
):
    session.return_value.__enter__.return_value = client
    delivery.action_approve()
    env.cr.rollback()
    send.assert_not_called()
    assert delivery.state == "review"
    delivery.action_approve()
    send.assert_not_called()
    env.cr.commit()
    env.invalidate_all()
    assert delivery.state == "pending", delivery.state
    _after_commit(env.registry, env.uid, company.id, delivery.id)
    send.assert_called_once()
    assert send.call_args.kwargs["url"] == "https://example.invalid/v2/files/maventa"
    body = json.loads(send.call_args.kwargs["data"])
    assert (
        body["InvoiceId"] == delivery.invoice_uuid and body["CompanyUuid"] == delivery.sender_uuid
    )
    assert body["Recipient"] == delivery.recipient and base64.b64decode(
        body["Content"]
    ) == base64.b64decode(delivery.xml)
    delivery.action_refresh()
    env.cr.commit()
    assert check.call_args.kwargs["url"].endswith(
        "/MAVENTA_SENT_STATUS_V1/" + delivery.invoice_uuid
    )
    assert delivery.state == "delivered" and move.is_move_sent
    send.assert_called_once()
print("MAVENTA_OFFLINE_COMMIT_OK")
