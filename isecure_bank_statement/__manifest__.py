# SPDX-License-Identifier: AGPL-3.0-or-later
{
    "name": "ISECure Bank Statements",
    "version": "19.0.1.7.2",
    "category": "Accounting/Accounting",
    "summary": "Review and import Finnish CAMT.053 statements into a bank journal",
    "description": """
    Requires a separate paid ISECure File Exchange service or provisioned Bank
    Simulator account. Optional setup sends contact and company details, encrypted
    passwords, verification codes and service enrollment details to ISECure. Odoo
    stores the Data credentials encrypted after approval. Enabling a connection authorizes transmission of the Data
    account email, encrypted login proof, tenant API key, session token, bank,
    file filters and references to ISECure. Statements return to this database.
    An accountant confirms every journal import. Signed uploads require the separate
    ISECure Payment Uploads add-on.
    After a new Admin signs in, an optional link reports a live or simulator
    registration to ISECure website analytics only if you choose to share it.
    No Odoo account, company, bank or contact details are included.
    """,
    "author": "ISECure Oy",
    "website": "https://www.isecure.fi/en/odoo/?app=isecure_bank_statement",
    "support": "support@isecure.fi",
    "license": "AGPL-3",
    "images": ["static/description/example.png"],
    "depends": ["account_statement_import_camt"],
    "external_dependencies": {"python": ["isecure_client", "cryptography"]},
    "data": [
        "security/company.xml",
        "security/ir.model.access.csv",
        "views/statements.xml",
        "data/cron.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "isecure_bank_statement/static/src/setup.js",
            "isecure_bank_statement/static/src/setup.xml",
            "isecure_bank_statement/static/src/setup.scss",
        ],
    },
    "installable": True,
    "application": False,
}
