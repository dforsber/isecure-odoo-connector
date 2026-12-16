# SPDX-License-Identifier: AGPL-3.0-or-later
{
    "name": "ISECure Reconciliation",
    "summary": "Match reviewed provider postings to Finnish bank references",
    "version": "19.0.1.1.1",
    "description": """
    Compare imported Finnish EUR statement lines with posted provider entries. Open the bank connection and choose Match posted provider entries, or enable matching at import. Allocate partial and combined payments manually with OCA.
    Requires ISECure Bank Statements and OCA Account Reconcile on self-hosted Odoo 19 with ISECure Python SDK 2.3.0. Live data requires a separate paid ISECure service and authorized access. Use an isolated company for Bank Simulator practice.
    Matching runs inside Odoo. It uses references, dates, amounts and posted entries. Optional practice imports request synthetic documents from the ISECure Bank Simulator.
    Authorized downloads send the Data email, encrypted login proof, tenant API key, session token, file filters and references to ISECure. Downloads can mark files as read.
    """,
    "support": "support@isecure.fi",
    "images": ["static/description/example.png"],
    "application": False,
    "category": "Accounting/Accounting",
    "license": "AGPL-3",
    "author": "ISECure Oy",
    "website": "https://www.isecure.fi/en/odoo/?app=isecure_reconciliation",
    "depends": ["isecure_bank_statement", "account_reconcile_oca"],
    "data": ["security/company.xml", "security/ir.model.access.csv", "views/main.xml"],
    "installable": True,
}
