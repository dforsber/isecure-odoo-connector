# SPDX-License-Identifier: AGPL-3.0-or-later
"""Only Data credentials cross this boundary. No ordinary user has model access."""

import json
import os
import stat
from pathlib import Path
from tempfile import NamedTemporaryFile

from cryptography.fernet import Fernet, InvalidToken

from odoo import fields, models, tools

from .camt import Hold

PREFIX = "managed_"


def _cipher(create=False):
    # Outside the filestore (and therefore outside ordinary database exports).
    directory = Path(tools.config["data_dir"]) / "isecure-keys"
    if create:
        directory.mkdir(mode=0o700, exist_ok=True)
    metadata = directory.lstat()
    if not stat.S_ISDIR(metadata.st_mode) or metadata.st_mode & 0o077:
        raise PermissionError
    key = directory / "data.key"
    if create and not key.exists():
        # Publish only a complete key. A concurrent first connection can win.
        with NamedTemporaryFile(dir=directory) as out:
            out.write(Fernet.generate_key())
            out.flush()
            os.fsync(out.fileno())
            try:
                os.link(out.name, key)
            except FileExistsError:
                pass
    with os.fdopen(os.open(key, os.O_RDONLY | os.O_NOFOLLOW), "rb") as src:
        info = os.fstat(src.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            raise PermissionError
        return Fernet(src.read(45))


class DataAccess(models.Model):
    _name = "isecure.data.access"
    _description = "Encrypted ISECure Data access"
    _rec_name = "connection_id"

    connection_id = fields.Many2one("isecure.bank.connection", required=True, ondelete="cascade")
    ciphertext = fields.Text(required=True, copy=False)
    _one_connection = models.Constraint("UNIQUE(connection_id)", "Access already configured.")

    def _binding(self, connection):
        return dict(
            database=self.env.cr.dbname,
            company_id=connection.company_id.id,
            journal_id=connection.journal_id.id,
            iban=connection.iban,
            bank=connection.bank,
        )

    def _read_access(self, connection):
        row = self.sudo().search([("connection_id", "=", connection.id)], limit=1)
        if row:
            try:
                item = json.loads(_cipher().decrypt(row.ciphertext.encode()))
                if (
                    item["alias"] == connection.profile
                    and item["id"] == connection.id
                    and item["binding"] == self._binding(connection)
                ):
                    return item
            except (InvalidToken, KeyError, TypeError, OSError, ValueError):
                pass
        raise Hold("Reconnect this account through ISECure Setup.")

    def _replace_access(self, connection, data):
        item = dict(
            alias=connection.profile,
            id=connection.id,
            binding=self._binding(connection),
            data=data,
            providers=[connection.bank] if connection.bank in ("maventa", "mobilepay") else [],
        )
        encoded = (
            _cipher(create=not self.sudo().search_count([]))
            .encrypt(json.dumps(item).encode())
            .decode()
        )
        row = self.sudo().search([("connection_id", "=", connection.id)], limit=1)
        if row:
            row.write({"ciphertext": encoded})
        else:
            self.sudo().create({"connection_id": connection.id, "ciphertext": encoded})
