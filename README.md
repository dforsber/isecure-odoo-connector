# ISECure for Odoo 19 Community

**TL;DR** — Import Finnish bank statements and optionally send signed SEPA payments through the ISECure File Exchange API.

| Install | What it does |
| --- | --- |
| `isecure_bank_statement` | Review a EUR statement and import it into one bank journal. No outgoing payments. |
| `isecure_bank_payment` | Add signed payment orders, bank feedback and manual posting. Requires the statement module. |

Both add-ons are free under AGPL-3.0-or-later. Live use requires a paid ISECure subscription. Tested with Bank Simulator. OP and Nordea still require live bank qualification.

## Try it locally

Install Docker with Compose v2, Python 3 and OpenSSL. Run from the repository root.

```sh
scripts/local test      # No ISECure account needed
scripts/local init      # Start the demo with a synthetic Finnish IBAN
scripts/local profile   # Enter dedicated simulator Data credentials
```

Open `http://127.0.0.1:18069/odoo`. Sign in as `admin` with the generated password file shown by init. Enable the simulator under **Invoicing → ISECure → Bank connections**.

- **Statements** — Check for statements, download queued files and review the Statement inbox before importing.
- **Payments** — On a confirmed SEPA order choose **Prepare for ISECure**. Review the XML, sign externally and approve. Follow **Payment submissions**. A successful upload alone never posts payments.

See `PAYMENTS.md` for setup, signing, supported formats and recovery. Live uploads are off by default.
