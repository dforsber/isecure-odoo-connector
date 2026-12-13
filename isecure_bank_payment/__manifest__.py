# SPDX-License-Identifier: AGPL-3.0-or-later
{
    "name": "Finnish SEPA Payment Uploads",
    "version": "19.0.1.0.0",
    "category": "Accounting/Accounting",
    "summary": "Review and submit signed SEPA payment orders and follow bank feedback",
    "description": """
    Optional ISECure File Exchange integration for OCA payment orders.
    Requires a paid subscription or Bank Simulator access. Approval sends the SEPA file
    and detached signatures through ISECure. Bank status reports return to Odoo.
    Signing keys stay outside Odoo. Test each bank agreement before live use.
    """,
    "author": "ISECure Oy",
    "support": "support@isecure.fi",
    "license": "AGPL-3",
    "images": ["static/description/payment_submissions.png"],
    "depends": ["isecure_bank_statement", "account_banking_sepa_credit_transfer"],
    "data": [
        "security/payment.xml",
        "security/ir.model.access.csv",
        "views/payment.xml",
        "data/cron.xml",
    ],
    "installable": True,
    "application": False,
}
