# SPDX-License-Identifier: AGPL-3.0-or-later
"""Render Odoo Apps worked examples with librsvg's rsvg-convert."""
import subprocess
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# The two bills in the SEPA file and the MobilePay payout also appear on the statement.
EXAMPLES = {
    "bank_statement": (
        "Bank Statements",
        58,
        "CAMT.053 imports",
        "#84dfed",
        [
            ("Opening balance", "€1,000.00"),
            ("MobilePay payout", "+€125.50"),
            ("SEPA payments", "−€200.00"),
            ("Closing balance", "€925.50"),
        ],
    ),
    "bank_payment": (
        "Payment Uploads",
        57,
        "Signed SEPA files",
        "#d0baff",
        [
            ("Supplier invoice A", "€125.50"),
            ("Supplier invoice B", "€74.50"),
            ("SEPA file total", "€200.00"),
        ],
    ),
    "maventa": (
        "Maventa",
        66,
        "Supplier invoices",
        "#87ebca",
        [
            ("Net amount", "€100.00"),
            ("VAT · 25.5%", "€25.50"),
            ("Draft vendor bill", "€125.50"),
        ],
    ),
    "mobilepay": (
        "Vipps MobilePay",
        60,
        "Daily settlements",
        "#a9c5ff",
        [
            ("Captured", "€150.00"),
            ("Refunds", "−€20.00"),
            ("Fees", "−€4.50"),
            ("Net payout", "€125.50"),
        ],
    ),
    "reconciliation": (
        "Reconciliation",
        66,
        "Finnish references",
        "#ffce94",
        [
            ("Reference", "8700042001"),
            ("Posted payout", "€125.50"),
            ("Bank credit", "€125.50"),
            ("Difference", "€0.00"),
        ],
    ),
}


def text(x, y, size, label, color, weight="normal", anchor="start"):
    return (
        f'<text x="{x}" y="{y}" font-family="Helvetica Neue,Arial,sans-serif" '
        f'font-size="{size}" fill="{color}" font-weight="{weight}" text-anchor="{anchor}">'
        f"{escape(label)}</text>"
    )


def cover(name, size, subtitle, accent, rows):
    svg = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="640">',
        '<rect width="1280" height="640" fill="#10223c"/>',
        f'<rect x="70" y="156" width="76" height="7" rx="3" fill="{accent}"/>',
        text(70, 98, 32, "ISECure  /  Odoo 19", accent, "bold"),
        text(68, 302, size, name, "white", "bold"),
        text(70, 367, 38, subtitle, "#deebf8"),
        text(70, 554, 26, "FINLAND     /     EUR", accent, "bold"),
        '<rect x="618" y="74" width="592" height="492" rx="26" fill="#f3f8fc"/>',
        text(666, 150, 26, "WORKED EXAMPLE", "#46617c", "bold"),
    ]
    for n, (label, amount) in enumerate(rows):
        last = n == len(rows) - 1
        y = 496 if last else 237 + n * 71
        if last:
            svg.append(
                f'<rect x="642" y="433" width="544" height="98" rx="14" fill="{accent}"/>'
            )
        svg.append(text(666, y, 30, label, "#172d44", "bold" if last else "normal"))
        svg.append(text(1156, y, 32, amount, "#172d44", "bold", "end"))
    return ("".join(svg) + "</svg>").encode()


if __name__ == "__main__":
    for module, data in EXAMPLES.items():
        dest = ROOT / f"isecure_{module}/static/description/example.png"
        subprocess.run(
            ["rsvg-convert", "-o", str(dest)], input=cover(*data), check=True
        )
