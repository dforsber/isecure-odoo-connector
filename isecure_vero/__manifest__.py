# SPDX-License-Identifier: AGPL-3.0-or-later
{
    "name": "ISECure Vero VAT Test",
    "summary": "Prepare Finnish VAT returns and verify submissions in Vero's test environment",
    "version": "19.0.1.0.0",
    "category": "Accounting/Accounting",
    "license": "AGPL-3",
    "author": "ISECure Oy",
    "depends": ["isecure_bank_statement", "l10n_fi"],
    "data": [
        "security/company.xml",
        "security/ir.model.access.csv",
        "views/returns.xml",
    ],
    "description": """For synthetic Finnish EUR companies only. Review tagged VAT amounts, approve a snapshot, submit to Vero test and compare the filed return. Requires an enrolled test certificate and server profile. Sends the test business ID, period, VAT totals and synthetic contact to Vero. No production endpoint.""",
    "installable": True,
}
