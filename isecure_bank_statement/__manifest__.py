# SPDX-License-Identifier: AGPL-3.0-or-later
{
    "name": "Finnish Bank Statements",
    "version": "19.0.1.5.1",
    "category": "Accounting/Accounting",
    "summary": "Review and import Finnish CAMT.053 statements into a bank journal",
    "description": """
    Requires a separate paid ISECure File Exchange service or provisioned Bank
    Simulator account. Enabling a connection authorizes transmission of the Data
    account email, encrypted login proof, tenant API key, session token, bank,
    file filters and references to ISECure. Statements return to this database.
    An accountant confirms every journal import. Signed uploads require the separate
    Finnish SEPA Payment Uploads add-on.
    """,
    "author": "ISECure Oy",
    "support": "support@isecure.fi",
    "license": "AGPL-3",
    "images": ["static/description/statement_review.png"],
    "depends": ["account_statement_import_camt"],
    "external_dependencies": {"python": ["isecure_client"]},
    "data": [
        "security/company.xml",
        "security/ir.model.access.csv",
        "views/statements.xml",
        "data/cron.xml",
    ],
    "installable": True,
    "application": False,
}
