# SPDX-License-Identifier: AGPL-3.0-or-later
"""One-time customer setup rehearsal. Never seed a connection or real IBAN."""

import os

from odoo import Command

if (
    env.cr.dbname != "isecure_demo"
    or env["account.move"].search_count([])
    or env["isecure.bank.connection"].search_count([])
):
    raise RuntimeError("Use setup only on a fresh isolated demo. Use start to resume.")
company = env.company
company.write(
    {
        "currency_id": env.ref("base.EUR").id,
        "name": "ISECure · Setup demo",
        "country_id": env.ref("base.fi").id,
    }
)
if company.chart_template != "fi":
    env["account.chart.template"].try_loading("fi", company, install_demo=False)
assert company.chart_template == "fi" and env["account.tax"].search_count(
    [
        ("company_id", "=", company.id),
        ("type_tax_use", "=", "purchase"),
        ("amount", "=", 25.5),
    ]
)
env.ref("base.user_admin").write(
    {
        "password": os.environ["LOCAL_ADMIN_PASSWORD"],
        "group_ids": [
            Command.link(env.ref(k).id)
            for k in (
                "account.group_account_manager",
                "account.group_account_user",
                "account_payment_order.group_account_payment",
                "isecure_bank_payment.group_approver",
            )
        ],
    }
)
env.cr.commit()
print("READY")
