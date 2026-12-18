# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bind a confirmed OCA order to one immutable Processing export."""

import json
import os
import re
from contextlib import contextmanager, nullcontext
from decimal import Decimal
from uuid import UUID

from odoo.addons.isecure_bank_statement.banks import BANKS, PAYMENT_BANKS, V3
from odoo.addons.isecure_bank_statement.models import gateway
from odoo.addons.isecure_bank_statement.models.camt import Hold, require
from stdnum import iban

from . import sepa


def binding(profile, kind):
    try:
        selected = profile["processing"][kind]
        key, revision = selected["profile_id"], selected["profile_revision"]
        if (
            isinstance(key, str)
            and str(UUID(key)) == key
            and isinstance(revision, str)
            and re.fullmatch(r"[1-9][0-9]{0,19}", revision)
        ):
            return key, revision
    except (ValueError, KeyError, TypeError):
        pass
    raise Hold(f"Configure a Processing profile ID and revision for {kind} payments.")


def _transfer(pay, conn, namespace):
    lines = pay.payment_line_ids.sorted("id")
    partner = pay.partner_id
    target = pay.partner_bank_id
    require(
        pay.state == "draft"
        and pay.payment_type == "outbound"
        and pay.company_id == conn.company_id
        and pay.journal_id == conn.journal_id
        and pay.currency_id.name == "EUR"
        and pay.amount > 0
        and target.allow_out_payment
        and iban.is_valid(target.sanitized_acc_number or "")
        and lines
        and all(
            line.date == pay.payment_line_date
            and line.communication
            and line.partner_bank_id == target
            and line.partner_id == partner
            and line.currency_id == pay.currency_id
            for line in lines
        )
        and pay.currency_id.compare_amounts(sum(lines.mapped("amount_currency")), pay.amount) == 0,
        "Check the payment lines, amount, dates and trusted EUR beneficiary account.",
    )
    require(
        partner.name
        and partner.country_id.code
        and partner.city
        and partner.street
        and target.bank_id.bic,
        "Add the beneficiary's name, street, city, country and bank BIC before export.",
    )
    if all(line.communication_type == "normal" for line in lines):
        text = " ".join(line.communication for line in lines)
        require(
            0 < len(text.strip()) <= 140 and len(text) <= 140,
            "Use a payment message of up to 140 characters.",
        )
        remittance = {"remittance_type": "unstructured", "text_lines": [text]}
    else:
        require(
            len(lines) == 1 and lines.communication_type == "structured",
            "Separate structured references into individual payments.",
        )
        remittance = {
            "remittance_type": "structured_creditor_reference",
            "reference_scheme_id": "SCOR",
            "reference": "".join(lines.communication.split()),
        }
    address = {
        "country_code": partner.country_id.code,
        "town_name": partner.city,
        "address_lines": [partner.street] + ([partner.street2] if partner.street2 else []),
    }
    bank = BANKS.get(conn.bank)
    if bank and bank.pain == V3:
        # The 2009 Finnish profiles accept only two unstructured address lines.
        address.pop("town_name")
        lines = [
            ", ".join(address["address_lines"]),
            " ".join(filter(None, (partner.zip, partner.city))),
        ]
        require(
            all(len(line) <= 70 for line in lines), "Use two address lines of up to 70 characters."
        )
        address["address_lines"] = lines
    return {
        "external_id": "E2E-" + sepa.digest(f"{namespace}/{pay.id}".encode())[:31],
        "money": {"amount": format(Decimal(str(pay.amount)), ".2f"), "currency": "EUR"},
        "creditor": {
            "name": partner.name,
            "identifiers": [],
            "postal_address": address,
        },
        "creditor_account": {
            "account_type": "iban",
            "iban": target.sanitized_acc_number,
        },
        "creditor_agent": {"agent_type": "bic", "bic": target.bank_id.bic},
        "remittance": remittance,
        "options": [],
    }


def source(order, conn, today):
    require(
        order.payment_type == "outbound"
        and order.payment_method_id.code == "sepa_credit_transfer"
        and order.sepa
        and order.company_id == conn.company_id
        and order.journal_id == conn.journal_id
        and order.payment_ids
        and order.payment_ids.payment_line_ids == order.payment_line_ids
        and conn.iban.startswith("FI")
        and iban.is_valid(conn.iban),
        "Use a confirmed SEPA order and the matching Finnish bank journal.",
    )
    days = set(order.payment_line_ids.mapped("date"))
    require(
        len(days) == 1 and all(days) and min(days) >= today,
        "Use one current or future execution date per order.",
    )
    database = order.env["ir.config_parameter"].sudo().get_param("database.uuid")
    namespace = f"{database}/{conn.company_id.id}/{order.id}"
    transfers = [_transfer(pay, conn, namespace) for pay in order.payment_ids.sorted("id")]
    kinds = {t["remittance"]["remittance_type"] for t in transfers}
    require(len(kinds) == 1, "Use separate orders for messages and structured references.")
    options = []
    bank = BANKS.get(conn.bank)
    if bank and bank.submission_date:
        # Bind the actual proposed submission day into the approval digest.
        options.append(
            dict(option_type="proposed_submission_date", proposed_submission_date=today.isoformat())
        )
    kind = "unstructured" if kinds.pop() == "unstructured" else "creditor-reference"
    return kind, {
        "requested_execution_date": min(days).isoformat(),
        "transfers": transfers,
        "options": options,
    }


def fingerprint(body, route, selected):
    return sepa.digest(
        json.dumps([body, route, selected], sort_keys=True, allow_nan=False).encode()
    )


def check_profile(conn, remote, selected, kind):
    candidates = ("nordea", "osuuspankki") if conn.bank == "simulator" else (conn.bank,)
    allowed = {
        BANKS[code].profile_id(kind): BANKS[code]
        for code in candidates
        if code in PAYMENT_BANKS and BANKS[code].profile_id(kind)
    }
    require(
        isinstance(remote, dict) and isinstance(remote.get("bank_profile_id"), str),
        "Processing did not return a bank profile. Check the profile ID and access.",
    )
    bank = allowed.get(remote["bank_profile_id"])
    require(
        remote.get("state") == "active"
        and (remote.get("payment_export_profile_id"), remote.get("profile_revision")) == selected
        and bank
        and remote.get("renderer_profile_id", remote["bank_profile_id"])
        == remote["bank_profile_id"]
        and sepa.same_bic(remote.get("debtor_agent_bic"), bank.bic)
        and remote.get("message_definition", bank.pain) == bank.pain
        and remote.get("xml_namespace", sepa.PREFIX + bank.pain) == sepa.PREFIX + bank.pain
        and remote.get("debtor_account_currency") == "EUR"
        and remote.get("debtor_account_identifier") == conn.iban
        and sepa.same_bic(
            remote.get("debtor_agent_bic"), conn.journal_id.bank_account_id.bank_id.bic
        ),
        "Check the active Processing profile, revision, bank, debtor IBAN, BIC and currency.",
    )
    if bank.profile.endswith("-c2psp-v9"):
        service_id = remote.get("debtor_bank_agreement_id")
        require(
            isinstance(service_id, str) and re.fullmatch(r"[a-zA-Z0-9]{9}", service_id),
            "Check the nine-character service ID from your outgoing payments agreement in Processing.",
        )


@contextmanager
def session(conn, profile, channel=None):
    # Older statement-only installations can still read reports after an upgrade.
    try:
        from isecure_client import ProcessingClient, ProcessingError
    except ImportError:
        raise Hold("Install ISECure Python SDK 2.1 or later for payment preparation.") from None
    try:
        if conn.bank == "simulator":
            # Never forward simulator credentials to production.
            identity = profile.get("synthetic_processing")
            require(
                os.getenv("ISECURE_ENABLE_SYNTHETIC_PROCESSING") == "yes"
                and isinstance(identity, dict)
                and identity.get("api_key")
                and identity.get("id_token")
                and identity["api_key"] != profile.get("data", {}).get("api_key"),
                "Simulator export needs a separate temporary production Processing test identity.",
            )
            yield ProcessingClient(api_key=identity["api_key"], id_token=identity["id_token"])
        else:
            login = (
                gateway.session(conn, profile=profile) if channel is None else nullcontext(channel)
            )
            with login as account:
                yield account.processing()
    except ProcessingError as exc:
        raise Hold(
            f"{exc}. Check Processing access, profile and payment details. No bank upload attempted."
        ) from None
    except ValueError:
        raise Hold(
            "Check the Processing profile and payment order. No bank upload attempted."
        ) from None


def prepare(conn, profile, kind, body, selected, fingerprint):
    with session(conn, profile) as api:
        remote = api.get_profile(selected[0])
        check_profile(conn, remote, selected, kind)
        key = "odoo-" + fingerprint[:30]
        result = api.prepare_file(remote, dict(body, external_id=key), idempotency_key=key)
        require(
            (result.profile_id, result.profile_revision) == selected
            and result.digest == "sha256:" + sepa.digest(result.content),
            "The Processing file does not match the requested export.",
        )
        return result


def check_before_upload(item, channel, profile, today):
    if item.connection_id.bank == "simulator":
        return
    selected = (item.processing_profile_id, item.processing_profile_revision)
    kind, _ = source(item.order_id, item.connection_id, today)
    require(binding(profile, kind) == selected, "The payment profile changed.")
    with session(item.connection_id, profile, channel) as api:
        check_profile(item.connection_id, api.get_profile(selected[0]), selected, kind)
