# SPDX-License-Identifier: AGPL-3.0-or-later
{
    "name": "ISECure Payment Uploads",
    "version": "19.0.1.6.0",
    "category": "Accounting/Accounting",
    "summary": "Review and submit signed SEPA payment orders and follow bank feedback",
    "description": """
    ISECure Processing generates XML from confirmed OCA payment orders.
    Requires Processing and either File Exchange or Bank Simulator access. Approval sends the SEPA file
    and detached signatures through ISECure. Bank status reports return to Odoo.
    Private signing keys stay on the signer’s device. Test each bank agreement before live use.
    """,
    "author": "ISECure Oy",
    "website": "https://www.isecure.fi/en/odoo/?app=isecure_bank_payment",
    "support": "support@isecure.fi",
    "license": "AGPL-3",
    "images": ["static/description/example.png"],
    "depends": ["isecure_bank_statement", "account_banking_sepa_credit_transfer"],
    "external_dependencies": {"bin": ["gpg"]},
    "assets": {
        "web.assets_backend": ["isecure_bank_payment/static/src/*.js", "isecure_bank_payment/static/src/*.xml"],
    },
    "data": [
        "security/payment.xml",
        "security/ir.model.access.csv",
        "views/payment.xml",
        "views/settings.xml",
        "data/cron.xml",
    ],
    "installable": True,
    "application": False,
}
