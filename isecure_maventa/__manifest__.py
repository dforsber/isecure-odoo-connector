# SPDX-License-Identifier: AGPL-3.0-or-later
{
    "name": "ISECure Maventa",
    "summary": "Import received Finnish supplier invoices as draft bills",
    "version": "19.0.1.1.0",
    "description": """
    Import received Finnish EUR invoices as draft vendor bills. Check supplier and buyer IDs, totals and tax against the original before you post.
    Requires ISECure Reconciliation, Finnish Bank Statements and OCA Account Reconcile on self-hosted Odoo 19 with ISECure Python SDK 2.2.0. Live data requires a separate paid ISECure service and authorized access. Use an isolated company for Bank Simulator practice.
    Invoice requests use your ISECure Data account. Odoo receives supplier and buyer identifiers, invoice numbers, dates, references and totals. No line-level VAT breakdown is supplied.
    Authorized downloads send the Data email, encrypted login proof, tenant API key, session token, file filters and references to ISECure. Downloads can mark files as read.
    """,
    "support": "support@isecure.fi",
    "images": ["static/description/example.png"],
    "application": False,
    "category": "Accounting/Accounting",
    "license": "AGPL-3",
    "author": "ISECure Oy",
    "depends": ["isecure_reconciliation"],
    "data": ["security/company.xml", "security/ir.model.access.csv", "views/main.xml"],
    "installable": True,
}
