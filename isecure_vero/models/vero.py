# SPDX-License-Identifier: AGPL-3.0-or-later
"""Finnish self-assessed tax v2, certificate-based test service only."""

import json
import os
import re
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import requests

BASE = "https://apitest.vero.fi/FIS/Return/SAT/Test/"
PERIODS = "GetVATPeriods/v1"
FILE = "FileVATReturn/v2"
LOOKUP = "GetFiledVATReturn/v2"
REASONS = [
    ("CLC", "Calculation error"),
    ("LGL", "Legal practice"),
    ("TXA", "Tax audit guidance"),
    ("LAW", "Law interpretation"),
]
SALES = "VATOnDomesticSalesByTaxRate"
PURCHASES = "VATOnPurchasesAndImports"
BASES = "SalesPurchasesImports"
DEDUCTION = "DeductibleVAT"
# Apply the l10n_fi report expressions to signed Odoo 19 ledger balances.
GROUPS = {
    SALES: {
        "HighVATRate": ("-fi_320", "-fi_301"),
        "MediumVATRate": ("-fi_321", "-fi_302"),
        "LowVATRate": ("-fi_303",),
    },
    PURCHASES: {
        "GoodsFromEUMemberStates": ("fi_305",),
        "ServicesFromEUMemberStates": ("fi_tax_306",),
        "ImportOfGoodsOutsideEU": ("-fi_340",),
        "ConstructionServicesAndScrapMetal": ("-fi_318",),
    },
    BASES: {
        "ZeroVATRateTurnover": ("-fi_304",),
        "SalesOfGoodsToEUMemberStates": ("-fi_311",),
        "SalesOfServicesToEUMemberStates": ("-fi_312",),
        "PurchasesOfGoodsFromEUMemberStates": ("fi_base_purchase_goods_eu",),
        "PurchasesOfServicesFromEUMemberStates": ("fi_base_306",),
        "ImportsOfGoodsFromOutsideEU": ("fi_base_340",),
        "SalesOfConstructionServicesAndScrapMetal": ("-fi_319",),
        "PurchasesOfConstructionServicesAndScrapMetal": ("fi_base_318",),
    },
}
TAGS = {
    tag.lstrip("-")
    for group in GROUPS.values()
    for tags in group.values()
    for tag in tags
} | {"fi_307"}
PAIRS = {
    "GoodsFromEUMemberStates": "PurchasesOfGoodsFromEUMemberStates",
    "ServicesFromEUMemberStates": "PurchasesOfServicesFromEUMemberStates",
    "ImportOfGoodsOutsideEU": "ImportsOfGoodsFromOutsideEU",
    "ConstructionServicesAndScrapMetal": "PurchasesOfConstructionServicesAndScrapMetal",
}


def details(amounts):
    if set(amounts) - TAGS:
        raise ValueError
    values = {
        group: {
            name: sum(
                (-1 if tag.startswith("-") else 1) * amounts.get(tag.lstrip("-"), 0)
                for tag in tags
            )
            for name, tags in mapping.items()
        }
        for group, mapping in GROUPS.items()
    }
    for tax, base in PAIRS.items():
        if values[PURCHASES][tax] and not values[BASES][base]:
            raise ValueError
    net = (
        sum(values[SALES].values())
        + sum(values[PURCHASES].values())
        - amounts.get("fi_307", 0)
    )
    return {
        **{
            group: {name: value / 100 for name, value in row.items()}
            for group, row in values.items()
        },
        DEDUCTION: amounts.get("fi_307", 0) / 100,
    }, net


def profile(db, company, business):
    directory = Path(os.environ.get("ISECURE_VERO_TEST_DIR", ""))
    if (
        os.getenv("ISECURE_VERO_TEST_DB") != db
        or not directory.is_absolute()
        or not re.fullmatch(r"[a-zA-Z0-9_-]+", db)
        or not re.fullmatch(r"[0-9]{7}-[0-9]", business or "")
    ):
        raise ValueError
    prefix = directory / f"{db}-{company}-{business}"
    config, cert, key = [prefix.with_suffix(ext) for ext in (".json", ".crt", ".key")]
    if any(p.is_symlink() or not p.is_file() for p in (config, cert, key)) or any(
        p.stat().st_mode & 0o077 for p in (config, key)
    ):
        raise ValueError
    cfg = json.loads(config.read_text(encoding="utf-8"))
    if (
        not isinstance(cfg, dict)
        or not re.fullmatch(r"[!-~]{40}", cfg["software_key"])
        or cfg.get("synthetic") is not True
    ):
        raise ValueError
    return {"cert": (str(cert), str(key)), "software_key": cfg["software_key"]}


class Rejected(Exception):
    """Structured 400 on filing. Other errors may be ambiguous."""


def request(config, operation, payload):
    if operation not in (PERIODS, FILE, LOOKUP):
        raise ValueError
    headers = {
        "Vero-SoftwareKey": config["software_key"],
        "User-Agent": "ISECure-Odoo-VAT-Test/19.0",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    with requests.Session() as session:
        session.trust_env = False
        response = session.post(
            BASE + operation,
            json=payload,
            cert=config["cert"],
            headers=headers,
            allow_redirects=False,
            timeout=(4, 18),
        )
        if len(response.content) > 524288:
            raise ValueError
        data = response.json(parse_float=Decimal)
        if not isinstance(data, dict):
            raise ValueError
        if (
            response.status_code == 400
            and operation == FILE
            and re.fullmatch(r"[0-9]{4}", str(data.get("ErrorCode", "")))
        ):
            raise Rejected(str(data["ErrorCode"]))
        if response.status_code != 200:
            raise ValueError
        return data


def matches_period(result, start, end, frequency, replacement, imports):
    rows = [row for row in result["FilingPeriod"] if row["Period"] == end]
    if len(rows) != 1:
        return False
    row = rows[0]
    return (
        row["Frequency"] == frequency
        and row["StartDate"] == start
        and row["EndDate"] == end
        and row["Status"] == ("Processed" if replacement else "Missing")
        and (
            row.get("CustomsComparisonDataOnImportsOfGoods") is None
            or same(row["CustomsComparisonDataOnImportsOfGoods"], imports)
        )
    )


def receipt(result):
    key = result["UniqueIdentifier"]
    stamp = result["AcceptedTimestamp"]
    parsed = datetime.fromisoformat(
        re.sub(r"([+-][0-9]{2})\.([0-9]{2})$", r"\1:\2", stamp)
    )
    if not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", key) or parsed.tzinfo is None:
        raise ValueError
    return key, stamp


def same(actual, expected):
    return (
        type(actual) in (int, float, Decimal)
        and Decimal(str(actual)).is_finite()
        and Decimal(str(actual)) == Decimal(str(expected))
    )


def matches_filed(result, payload, net):
    expected = payload.get("VATDetails", details({})[0])
    if result["Status"] != "Processed" or not result.get("SubmittedDate"):
        return False
    if result.get("VATOnCashBasis") or result["DeductibleTax"].get("FileVATRelief"):
        return False
    return (
        same(result["TaxPayableOrNegativeTaxThatQualifiesForRefund"], net)
        and same(result["DeductibleTax"][DEDUCTION], expected[DEDUCTION])
        and all(
            same(
                result["VATOnDomesticSales" if group == SALES else group][field], value
            )
            for group in GROUPS
            for field, value in expected[group].items()
        )
    )
