# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read immutable version 1 simulator packs. No live provider uses this format."""

from base64 import b64decode
from collections import Counter
from hashlib import sha256

CONTENTS = {
    "MAVENTA_INVOICE_JSON_V1": ("maventa", 4),
    "MOBILEPAY_FUNDS_JSON_V1": ("mobilepay", 84),
    "MOBILEPAY_FEES_JSON_V1": ("mobilepay", 84),
    "camt.053.001.02": ("simulator", 28),
}


def unpack(document, seed, provider):
    if (
        type(document["version"]) is not int
        or document["version"] != 1
        or type(document["seed"]) is not int
        or document["seed"] != int(seed)
        or not isinstance(document["files"], list)
        or len(document["files"]) != 200
    ):
        raise ValueError
    seen = set()
    counts = Counter()
    files = []
    for row in document["files"]:
        meta = row["descriptor"]
        kind = meta["FileType"]
        ref = meta["FileReference"]
        bank, _ = CONTENTS[kind]
        if (
            row["bank"] != bank
            or meta["Status"] != "DLD"
            or ref in seen
            or not isinstance(row["content"], str)
        ):
            raise ValueError
        raw = b64decode(row["content"], validate=True)
        if not raw or sha256(raw).hexdigest()[:32] != ref:
            raise ValueError
        seen.add(ref)
        counts[kind] += 1
        if bank == provider:
            files.append((kind, raw))
    if not files or any(counts[kind] != count for kind, (_, count) in CONTENTS.items()):
        raise ValueError
    return files
