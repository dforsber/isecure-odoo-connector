# SPDX-License-Identifier: AGPL-3.0-or-later
"""Odoo collects approvals. File Exchange independently enforces the bank policy."""

import base64
import re
import subprocess
import tempfile
from pathlib import Path

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

from . import sepa
from .order import operator


# Multiple of three so Base64 fragments concatenate without intermediate padding.
REVIEW_CHUNK = 3 * 1024 * 1024


def policy(profile):
    if "signing" not in profile:
        return None
    rule = profile["signing"]
    if isinstance(rule, dict) and set(rule) == {"users", "count", "required"}:
        users, count, required = rule["users"], rule["count"], rule["required"]
        if (
            isinstance(users, dict)
            and isinstance(count, int)
            and not isinstance(count, bool)
            and 1 <= count <= len(users) <= 64
            and all(
                isinstance(uid, str)
                and re.fullmatch(r"[1-9][0-9]{0,9}", uid)
                and isinstance(fp, str)
                and re.fullmatch(r"[0-9A-F]{40}", fp)
                for uid, fp in users.items()
            )
            and len(set(users.values())) == len(users)
            and isinstance(required, list)
            and all(isinstance(uid, str) and uid in users for uid in required)
            and len(set(required)) == len(required) <= count
        ):
            return rule
    raise UserError("Check signing users, full fingerprints and required signers on the server.")


def verify(payload, signature, public, fingerprint):
    # OpenPGP.js certificates can contain SHA-3 preference metadata that PGPy
    # cannot decode. Verify in a fresh keyring without external key discovery.
    try:
        if not (
            isinstance(signature, str)
            and isinstance(public, str)
            and len(public) <= 128 * 1024
            and len(signature) <= 4096
            and public.startswith("-----BEGIN PGP PUBLIC KEY BLOCK-----")
            and public.count("-----BEGIN") == 1
            and len(sepa.signatures(signature)) == 1
        ):
            raise ValueError
        with tempfile.TemporaryDirectory() as home:

            def gpg(args, data):
                return (
                    subprocess.run(
                        [
                            "gpg",
                            "--no-options",
                            "--batch",
                            "--homedir",
                            home,
                            "--no-autostart",
                            "--disable-dirmngr",
                            "--no-auto-key-retrieve",
                            "--status-fd",
                            "1",
                            *args,
                        ],
                        input=data,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        timeout=5,
                        check=True,
                    )
                    .stdout.decode("ascii", "replace")
                    .splitlines()
                )

            gpg(
                ["--import-options", "import-minimal", "--import"],
                public.encode("ascii"),
            )
            lines = gpg(["--with-colons", "--list-keys"], b"")
            primaries = [line.split(":") for line in lines if line.startswith("pub:")]
            if len(primaries) != 1 or primaries[0][2] not in ("3072", "4096"):
                raise ValueError
            path = Path(home) / "payment.sig"
            path.write_bytes(signature.encode("ascii"))
            status = gpg(["--verify", str(path), "-"], payload)
            valid = [line.split() for line in status if line.startswith("[GNUPG:] VALIDSIG ")]
            # Require one binary document signature from this exact RSA primary
            # key, with SHA-256, SHA-384 or SHA-512. Reject revoked/expired status.
            if (
                len(valid) == 1
                and len(valid[0]) == 12
                and valid[0][2] == valid[0][11] == fingerprint
                and valid[0][8] == "1"
                and valid[0][9] in ("8", "9", "10")
                and valid[0][10] == "00"
                and sum(line.startswith("[GNUPG:] GOODSIG ") for line in status) == 1
            ):
                return
    except (ValueError, OSError, subprocess.SubprocessError, sepa.Hold):
        pass
    raise UserError("Signature verification failed. Check the key and refresh the payment.")


class Signing(models.Model):
    _inherit = "isecure.payment"

    signing_policy = fields.Json(readonly=True, copy=False)
    signing_log = fields.Json(readonly=True, copy=False)
    signing_summary = fields.Text(readonly=True, copy=False)
    browser_signing = fields.Boolean(readonly=True, copy=False)

    @api.model
    def signing_identity(self):
        operator(self.env)
        if not self.env.user.has_group("isecure_bank_payment.group_approver"):
            raise AccessError(self.env._("Payment approval permission required."))
        return {
            "scope": [
                self.env.cr.dbname,
                self.env["ir.config_parameter"].sudo().get_param("database.uuid"),
                self.env.company.id,
                self.env.uid,
            ],
            "name": self.env.user.name,
            "company": self.env.company.name,
            "uid": self.env.uid,
        }

    def action_browser_sign(self):
        self.ensure_one()
        self.check_access("read")
        return {
            "type": "ir.actions.client",
            "tag": "isecure.signing",
            "target": "new",
            "name": self.env._("Review and sign"),
            "params": {"payment": self.id},
        }

    def _signing_context(self):
        self._lock_operator()
        self.signing_identity()
        if self.company_id != self.env.company or self.state != "draft" or not self.browser_signing:
            raise UserError(
                self.env._("Select the payment company and an unsigned browser payment.")
            )
        profile, payload = self._validate_order()
        rule = policy(profile)
        if not rule or str(self.env.uid) not in rule["users"]:
            raise AccessError(self.env._("This user is not an assigned signer."))
        return rule, payload

    def signing_review(self):
        rule, payload = self._signing_context()
        signed = self.signing_log or {}
        return {
            "xml": base64.b64encode(payload[:REVIEW_CHUNK]).decode(),
            "parts": (len(payload) + REVIEW_CHUNK - 1) // REVIEW_CHUNK,
            "digest": self.digest,
            "fingerprint": rule["users"][str(self.env.uid)],
            "bank": self.bank,
            "order": self.order_id.display_name,
            "signed": str(self.env.uid) in signed,
            "progress": self.signing_summary,
        }

    def signing_part(self, digest, index):
        # Recheck the signer, company, draft and original bytes on every request.
        _, payload = self._signing_context()
        if (type(index) is not int or index < 1 or index * REVIEW_CHUNK >= len(payload)
                or digest != self.digest):
            raise UserError(self.env._("Payment changed or invalid document part. Reopen review."))
        start = index * REVIEW_CHUNK
        return base64.b64encode(payload[start:start + REVIEW_CHUNK]).decode()

    def sign_payment(self, digest, signature, public):
        rule, payload = self._signing_context()
        uid = str(self.env.uid)
        log = dict(self.signing_log or {})
        if digest != self.digest or uid in log:
            raise UserError(self.env._("Payment changed or already signed. Refresh the payment."))
        fingerprint = rule["users"][uid]
        verify(payload, signature, public, fingerprint)
        log[uid] = {
            "fingerprint": fingerprint,
            "at": fields.Datetime.to_string(fields.Datetime.now()),
            "digest": self.digest,
        }
        blocks = "\n".join(filter(None, [self.sudo().signatures, signature.strip()]))
        if len(sepa.signatures(blocks)) != len(log):
            raise UserError(self.env._("Signature count differs from the approval record."))
        self.sudo().write(
            {
                "signing_log": log,
                "signatures": blocks,
                "signing_summary": self._progress(rule, log),
            }
        )
        if len(log) >= rule["count"] and set(rule["required"]) <= log.keys():
            self._queue_approved(blocks)
        return {"queued": self.state == "queued"}

    def _progress(self, rule, log):
        lines = [self.env._("%s signed · minimum %s", len(log), rule["count"])]
        for uid in rule["users"]:
            user = self.env["res.users"].browse(int(uid)).exists()
            if not user:
                raise UserError(self.env._("Check assigned Odoo users in the signing profile."))
            status = log[uid]["at"] + " UTC" if uid in log else self.env._("Pending")
            label = self.env._(" (required)") if uid in rule["required"] else ""
            lines.append(f"{user.name}{label} · {status}")
        return "\n".join(lines)

    def _check_signers(self, profile):
        rule = policy(profile)
        if not rule and not self.browser_signing:
            return
        log = self.signing_log or {}
        if (
            not rule
            or not self.browser_signing
            or len(log) < rule["count"]
            or not set(rule["required"]) <= log.keys()
        ):
            raise UserError(self.env._("Missing payment approvals."))
        for uid, entry in log.items():
            user = self.env["res.users"].sudo().browse(int(uid))
            item = self.with_user(user).with_context(allowed_company_ids=[self.company_id.id])
            operator(item.env)
            if (
                not user.active
                or self.company_id not in user.company_ids
                or not user.has_group("isecure_bank_payment.group_approver")
                or rule["users"].get(uid) != entry["fingerprint"]
                or entry["digest"] != self.digest
            ):
                raise UserError(self.env._("A signing permission changed."))
            item.check_access("read")
            item.order_id.check_access("write")
