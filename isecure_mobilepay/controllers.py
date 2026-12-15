# SPDX-License-Identifier: AGPL-3.0-or-later
from odoo import http


class MobilePayReturn(http.Controller):
    @http.route(
        "/isecure/mobilepay/return",
        type="http",
        auth="public",
        methods=["GET"],
        sitemap=False,
    )
    def returned(self, **ignored):
        # A browser redirect is not a payment notification. Even replayed or
        # fabricated query strings have no route to a transaction or ledger.
        return http.Response(
            "Thank you. Check the payment status in your wallet. You can close this page.",
            headers=[
                ("Content-Type", "text/plain; charset=utf-8"),
                ("Cache-Control", "no-store"),
            ],
        )
