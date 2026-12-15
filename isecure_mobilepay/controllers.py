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

    @http.route(
        "/isecure/mobilepay/merchant",
        type="http",
        auth="user",
        methods=["POST"],
        csrf=True,
        sitemap=False,
    )
    def merchant(self, **params):
        from odoo.http import request

        req = request.httprequest
        saved = False
        try:
            if (
                not req.args
                and req.content_length
                and req.content_length < 12000
                and req.is_secure
                and req.headers.get("Sec-Fetch-Site", "same-origin") == "same-origin"
            ):
                with request.env.cr.savepoint():
                    source = (
                        request.env["isecure.mobilepay.source"]
                        .browse(int(params["id"]))
                        .exists()
                    )
                    if params.get("remove") == "yes":
                        params = {"revision": params["revision"], "remove": True}
                    source._save_merchant(params)
                    saved = True
        except Exception:
            saved = False
        return request.make_json_response(
            {"saved": saved}, headers=[("Cache-Control", "no-store")]
        )
