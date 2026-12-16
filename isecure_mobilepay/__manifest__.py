# SPDX-License-Identifier: AGPL-3.0-or-later
{
    "name": "ISECure Vipps MobilePay",
    "summary": "Import Vipps MobilePay funds and fee reports and review net payouts",
    "version": "19.0.1.2.1",
    "description": """
    Pair daily Vipps MobilePay funds and fee reports for each selected ledger. Review the draft journal entry before posting it.
    Requires ISECure Reconciliation, ISECure Bank Statements and OCA Account Reconcile on self-hosted Odoo 19 with ISECure Python SDK 2.3.0. Live data requires a separate paid ISECure service and authorized access. Use an isolated company for Bank Simulator practice.
    Report requests use your ISECure Data account. Odoo receives ledger identifiers, payout references, dates, transaction amounts, refunds and fees. Optional invoice links require a separate Vipps ePayment agreement and server configuration. Accounting managers can request, capture, cancel and fully refund wallet payments. The merchant sales unit, random reference, amount and return URL go directly to Vipps.
    Authorized downloads send the Data email, encrypted login proof, tenant API key, session token, file filters and references to ISECure. Downloads can mark files as read.
    """,
    "support": "support@isecure.fi",
    "images": ["static/description/example.png"],
    "application": False,
    "category": "Accounting/Accounting",
    "license": "AGPL-3",
    "author": "ISECure Oy",
    "website": "https://www.isecure.fi/en/odoo/?app=isecure_mobilepay",
    "depends": ["isecure_reconciliation"],
    "assets": {"web.assets_backend":["isecure_mobilepay/static/src/merchant.js","isecure_mobilepay/static/src/merchant.xml"]},
    "data": ["security/company.xml", "security/ir.model.access.csv", "views/main.xml", "views/links.xml"],
    "installable": True,
}
