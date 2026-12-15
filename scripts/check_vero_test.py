# SPDX-License-Identifier: AGPL-3.0-or-later
"""Run only with an isolated Odoo shell in an empty disposable database."""

import os
from unittest.mock import patch

from odoo.addons.isecure_vero.models import returns, vero

env = globals()["env"]  # Injected by the Odoo shell.
if not (
    __debug__
    and env.cr.dbname == "isecure_disposable_vat"
    and os.getenv("ISECURE_OFFLINE_TEST") == "yes"
):
    raise RuntimeError("Only run in the disposable VAT test database.")

company = env.company
company.country_id = env.ref("base.fi")
company.currency_id = env.ref("base.EUR")
company.company_registry = "9999999-2"
env["account.chart.template"].try_loading("fi", company=company, install_demo=False)
wizard = env["isecure.vero.prepare"].create(
    {"period_end": "2026-01-31", "no_activity": True}
)
report = env["isecure.vero.return"].browse(wizard.action_prepare()["res_id"])
report.action_approve()
env.cr.commit()
with (
    patch.object(vero, "profile", return_value={}),
    patch.object(vero, "request") as send,
):
    send.side_effect = [
        {
            "FilingPeriod": [
                {
                    "Frequency": "VATMON",
                    "Period": "2026-01-31",
                    "StartDate": "2026-01-01",
                    "EndDate": "2026-01-31",
                    "Status": "Missing",
                }
            ]
        },
        {
            "UniqueIdentifier": "Vero-test-01",
            "AcceptedTimestamp": "2026-02-01T10:00:00+02:00",
        },
    ]
    report.action_submit()
    env.cr.rollback()
    assert report.state == "approved" and not send.called
    report.action_submit()
    report.action_submit()
    assert not send.called
    env.cr.commit()
    returns.after_commit(env.registry, env.uid, company.id, report.id)
    env.invalidate_all()
    assert report.state == "received" and report.receipt_id == "Vero-test-01", (
        report.issue
    )
    assert [call.args[1] for call in send.call_args_list] == [vero.PERIODS, vero.FILE]
    print("Vero offline rollback, post-commit filing and repeat callback passed")
