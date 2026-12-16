# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fixed-host ePayment transport. Never accept credentials or endpoints from RPC."""

import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

import requests

ORIGINS = {"test": "https://apitest.vipps.no", "live": "https://api.vipps.no"}
TERMINAL = {"ABORTED": "cancelled", "TERMINATED": "cancelled", "EXPIRED": "expired"}


def check_mode(db, msn, mode):
    if not re.fullmatch(r"[0-9]{4,10}", msn or ""):
        raise ValueError
    if (
        mode not in ORIGINS
        or (mode == "test" and os.getenv("ISECURE_MOBILEPAY_TEST_DB") != db)
        or (
            mode == "live"
            and (
                os.getenv("ISECURE_ENABLE_MOBILEPAY_LINKS") != "yes"
                or os.getenv("ISECURE_ENABLE_PRODUCTION") != "yes"
            )
        )
    ):
        raise ValueError


def check_access(config, mode, msn):
    # A token confirms API access only. No payment request is made.
    with requests.Session() as session:
        session.trust_env = False
        reply = session.request(
            "POST",
            ORIGINS[mode] + "/accesstoken/get",
            headers={
                **common_headers(config, msn),
                "client_id": config["client_id"],
                "client_secret": config["client_secret"],
            },
            timeout=(4, 12),
            allow_redirects=False,
        )
        if reply.status_code != 200 or len(reply.content) > 262144:
            raise ValueError
        token = reply.json().get("access_token")
        if not isinstance(token, str) or not token:
            raise ValueError


def profile(db, company, msn, mode):
    root = Path(os.environ.get("ISECURE_MOBILEPAY_DIR", ""))
    if (
        not root.is_absolute()
        or not re.fullmatch(r"[a-zA-Z0-9_-]+", db)
        or not re.fullmatch(r"[0-9]{4,10}", msn or "")
    ):
        raise ValueError
    path = root / f"{db}-{company}-{msn}-{mode}.json"
    if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
        raise ValueError
    config = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(config, dict) or any(
        not isinstance(config.get(k), str) or not config[k].strip()
        for k in ("client_id", "client_secret", "subscription_key", "return_origin")
    ):
        raise ValueError
    check_mode(db, msn, mode)
    if not re.fullmatch(r"https://[a-zA-Z0-9.-]+", config["return_origin"]):
        raise ValueError
    return config


def link(url):
    if (
        not isinstance(url, str)
        or len(url) > 4096
        or not url.isascii()
        or any(ord(c) <= 32 or c in "\\<>\"'" for c in url)
    ):
        raise ValueError
    parts = urlsplit(url)
    if (
        parts.scheme != "https"
        or parts.netloc
        not in {
            "landing.vipps.no",
            "landing-test.vipps.no",
            "vipps.no",
            "vippsmobilepay.com",
            "checkout.vipps.no",
            "checkout-test.vipps.no",
        }
        or parts.fragment
    ):
        raise ValueError
    return url


def cents(obj):
    if (
        not isinstance(obj, dict)
        or obj.get("currency") != "EUR"
        or type(obj.get("value")) is not int
        or obj["value"] < 0
    ):
        raise ValueError
    return obj["value"]


def status(data, ref, total):
    if (
        not isinstance(data, dict)
        or data.get("reference") != ref
        or cents(data.get("amount")) != total
        or data.get("paymentMethod", {}).get("type") != "WALLET"
    ):
        raise ValueError
    state = data["state"]
    aggregate = data.get("aggregate")
    if state == "AUTHORIZED" and not aggregate:
        raise ValueError
    authorized, cancelled, captured, refunded = (
        [
            cents(aggregate[k + "Amount"])
            for k in ("authorized", "cancelled", "captured", "refunded")
        ]
        if aggregate is not None
        else [0] * 4
    )
    if captured + cancelled > authorized or authorized > total or refunded > captured:
        raise ValueError
    if state == "AUTHORIZED":
        if authorized != total or any(
            x not in (0, total) for x in (cancelled, captured, refunded)
        ):
            return "review"
        return (
            "refunded"
            if refunded
            else "captured" if captured else "cancelled" if cancelled else "authorized"
        )
    if any((authorized, captured, refunded, cancelled)):
        raise ValueError
    if state == "CREATED":
        return "open"
    if state not in TERMINAL:
        raise ValueError
    return TERMINAL[state]


def common_headers(config, msn):
    return {
        "Ocp-Apim-Subscription-Key": config["subscription_key"],
        "Merchant-Serial-Number": msn,
        "Content-Type": "application/json",
        "Vipps-System-Name": "Odoo",
        "Vipps-System-Version": "19.0",
        "Vipps-System-Plugin-Name": "ISECure",
        "Vipps-System-Plugin-Version": "19.0.1.2.1",
    }


def call(config, mode, msn, ref, total, operation):
    """Use one reference and a deterministic idempotency key per modification."""
    if not re.fullmatch(r"OD[0-9a-f]{32}", ref) or type(total) is not int or total <= 0:
        raise ValueError
    if operation not in {"create", "check", "capture", "cancel", "refund"}:
        raise ValueError
    common = common_headers(config, msn)
    with requests.Session() as session:
        session.trust_env = False

        def request(method, path, headers, body=None):
            response = session.request(
                method,
                ORIGINS[mode] + path,
                headers={**common, **headers},
                json=body,
                timeout=(4, 12),
                allow_redirects=False,
            )
            if (
                response.status_code not in (200, 201, 202)
                or len(response.content) > 262144
            ):
                raise ValueError
            return response.json()

        token = request(
            "POST",
            "/accesstoken/get",
            {
                "client_id": config["client_id"],
                "client_secret": config["client_secret"],
            },
        )["access_token"]
        if not isinstance(token, str) or not token:
            raise ValueError
        headers = {"Authorization": "Bearer " + token}
        path = "/epayment/v1/payments"
        amount = {"value": total, "currency": "EUR"}
        if operation == "create":
            result = request(
                "POST",
                path,
                {**headers, "Idempotency-Key": ref + "-create"},
                {
                    "reference": ref,
                    "amount": amount,
                    "paymentMethod": {"type": "WALLET"},
                    "userFlow": "WEB_REDIRECT",
                    "paymentDescription": "Invoice payment",
                    "returnUrl": config["return_origin"] + "/isecure/mobilepay/return",
                },
            )
            if result["reference"] != ref:
                raise ValueError
            return "open", link(result["redirectUrl"])
        path += "/" + ref
        if operation != "check":
            # Re-read before modifying. A locally cached authorization is insufficient.
            current = status(request("GET", path, headers), ref, total)
            if (
                current
                not in {
                    "capture": {"authorized"},
                    "cancel": {"open", "authorized"},
                    "refund": {"captured"},
                }[operation]
            ):
                return current, False
            request(
                "POST",
                path + "/" + operation,
                {**headers, "Idempotency-Key": ref + "-" + operation},
                {} if operation == "cancel" else {"modificationAmount": amount},
            )
        result = request("GET", path, headers)
        state = status(result, ref, total)
        return state, (
            link(result["redirectUrl"])
            if state == "open" and result.get("redirectUrl")
            else False
        )
