"""Run only in the isolated local Odoo shell, once per database."""

import json
import os
from datetime import date

assert env.cr.dbname == "isecure_demo"  # noqa: F821
Company = env.company
Journal = env["account.journal"]
Connection = env["isecure.bank.connection"]
iban = os.getenv("SIMULATOR_IBAN", "").replace(" ", "").upper()
conn = Connection.search([("profile", "=", "simulator")])
if not conn:
    if not iban:
        raise SystemExit("Set SIMULATOR_IBAN for this new demo database.")
    if env["account.move"].search_count([]):
        raise RuntimeError("Demo setup needs an empty database.")
    Company.write({"currency_id": env.ref("base.EUR").id, "name": "ISECure · Local demo"})
    journal = Journal.create(
        {
            "name": "Bank Simulator",
            "code": "SIM",
            "type": "bank",
            "bank_acc_number": iban,
            "company_id": Company.id,
        }
    )
    conn = Connection.create(
        {
            "company_id": Company.id,
            "journal_id": journal.id,
            "profile": "simulator",
            "start_date": date(2026, 1, 1),
        }
    )
    env.ref("base.user_admin").write(
        {"group_ids": [(4, env.ref("account.group_account_basic").id)]}
    )
    env.ref("base.user_admin").write({"password": os.environ["LOCAL_ADMIN_PASSWORD"]})
    env.cr.commit()
# Only the isolated simulator demo gets the approval role and SEPA v9 default.
assert conn.bank == "simulator" and conn.company_id.name == "ISECure · Local demo"
env.ref("base.user_admin").write(
    {
        "group_ids": [
            (4, env.ref("account_payment_order.group_account_payment").id),
            (4, env.ref("isecure_bank_payment.group_approver").id),
        ]
    }
)
env.ref("account_banking_sepa_credit_transfer.sepa_credit_transfer").pain_version = (
    "pain.001.001.09"
)
env.cr.commit()
print(
    "BINDING="
    + json.dumps(
        {
            "database": env.cr.dbname,
            "company_id": conn.company_id.id,
            "journal_id": conn.journal_id.id,
            "iban": conn.iban,
            "bank": conn.bank,
        }
    )
)
