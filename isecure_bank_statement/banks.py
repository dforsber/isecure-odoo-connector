# SPDX-License-Identifier: AGPL-3.0-or-later
"""File Exchange routes and the exact Finnish SEPA subset accepted by Processing."""

from dataclasses import dataclass
from types import MappingProxyType

CAMT = "camt.053.001.02"
V9 = "pain.001.001.09"
V3 = "pain.001.001.03"
REMITTANCES = ("unstructured", "creditor-reference")


@dataclass(frozen=True)
class Bank:
    label: str
    profile: str = ""
    bic: str = ""
    submission_date: bool = False
    statements: tuple = (CAMT,)
    certificate: bool = True

    @property
    def pain(self):
        if not self.profile:
            return None
        return V3 if self.profile.endswith("-v3") else V9

    def profile_id(self, kind):
        if self.profile and kind in REMITTANCES:
            return f"{self.profile}-finland-sepa-{kind}"
        return None


BANKS = MappingProxyType(
    {
        "aktia": Bank("Aktia", "aktia-c2b-v3", "HELSFIHH", True, (CAMT, "XT")),
        "danskebank": Bank("Danske Bank", "danske-c2b-v9", "DABAFIHH", True),
        "holvi": Bank("Holvi", certificate=False),
        "nordea": Bank("Nordea", "nordea-ca-v9", "NDEAFIHH"),
        "omasp": Bank("OmaSp", "omasp-c2psp-v9", "ITELFIHH", True, (CAMT, "XT")),
        "osuuspankki": Bank("OP", "op-c2b-v9", "OKOYFIHH", statements=(CAMT + " TI", CAMT)),
        "pop": Bank("POP Pankki", "pop-c2b-v3", "POPFFI22", True),
        "spankki": Bank("S-Pankki"),
        "sp": Bank("Säästöpankki", "saastopankki-c2psp-v9", "ITELFIHH", True, ("XT", CAMT)),
        "alandsbanken": Bank("Ålandsbanken", "alandsbanken-c2b-v9", "AABAFI22"),
    }
)
PAYMENT_BANKS = frozenset(code for code, bank in BANKS.items() if bank.pain)
