# SPDX-License-Identifier: AGPL-3.0-or-later
{
    "name": "ISECure Reconciliation",
    "summary": "Match reviewed provider postings to Finnish bank references",
    "version": "19.0.1.0.0",
    "category": "Accounting/Accounting",
    "license": "AGPL-3",
    "author": "ISECure Oy",
    "depends": ["isecure_bank_statement", "account_reconcile_oca"],
    "data": ["security/company.xml", "security/ir.model.access.csv", "views/main.xml"],
    "installable": True,
}
