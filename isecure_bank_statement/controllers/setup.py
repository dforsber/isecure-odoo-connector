# SPDX-License-Identifier: AGPL-3.0-or-later
import json

from odoo import http
from odoo.http import request
from ..models.camt import Hold


class Setup(http.Controller):
    @http.route("/isecure/setup/connect", type="http", auth="user", methods=["POST"], csrf=True)
    def connect(self, **params):
        # No model RPC, no request body in errors, no externally supplied context.
        result = {"error": "Could not connect. Check the journal, service and Data access."}
        try:
            req = request.httprequest
            if (
                not req.args
                and req.content_length
                and req.content_length < 24576
                and (req.is_secure or req.host.split(":")[0] in ("localhost", "127.0.0.1"))
                and req.headers.get("Sec-Fetch-Site", "same-origin") == "same-origin"
            ):
                with request.env.cr.savepoint():
                    payload = json.loads(params["payload"])
                    record = request.env["isecure.bank.connection"]._setup_save(payload)
                result = {"id": record}
        except Hold as exc:
            result = {"error": str(exc)}
        except Exception:
            # Even a remote exception may contain a request URL or provider credentials.
            pass
        return request.make_json_response(result, headers=[("Cache-Control", "no-store")])
