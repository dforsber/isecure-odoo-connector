# SPDX-License-Identifier: AGPL-3.0-or-later
{
    "name": "ISECure Maventa",
    "summary": "Send Finnish Peppol invoices and import supplier bills for review",
    "version": "19.0.1.3.2",
    "description": """
    Import received Finnish EUR invoices as draft vendor bills. Check supplier and buyer IDs, totals and tax against the original before you post.
    Requires ISECure Reconciliation, ISECure Bank Statements and OCA Account Reconcile on self-hosted Odoo 19 with ISECure Python SDK 2.3.0. Live data requires a separate paid ISECure service and authorized access. Use an isolated company for Bank Simulator practice.
    Invoice requests use your ISECure Data account. Odoo receives supplier and buyer identifiers, invoice numbers, dates, references and totals. Optional Peppol XML supplies net lines, VAT and embedded PDFs. Approved sales invoices and credit notes send invoice data and optional PDFs to Maventa through ISECure. Sending requires SDK 2.3 and invoice.send permission.
    Authorized downloads send the Data email, encrypted login proof, tenant API key, session token, file filters and references to ISECure. Downloads can mark files as read.
    """,
    "support": "support@isecure.fi",
    "images": ["static/description/example.png"],
    "application": False,
    "category": "Accounting/Accounting",
    "license": "AGPL-3",
    "author": "ISECure Oy",
    "website": "https://www.isecure.fi/en/odoo/?app=isecure_maventa",
    "depends": ["isecure_reconciliation", "account_edi_ubl_cii"],
    "data": ["security/company.xml", "security/ir.model.access.csv", "views/main.xml", "data/cron.xml"],
    "installable": True,
}
