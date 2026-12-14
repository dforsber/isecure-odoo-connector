# ISECure for Odoo 19 Community

**TL;DR** — Import Finnish bank statements through File Exchange. Generate SEPA files with ISECure Processing, sign in Odoo and send through File Exchange.

| Install | What it does |
| --- | --- |
| `isecure_bank_statement` | Review a EUR statement and import it into one bank journal. No outgoing payments. |
| `isecure_bank_payment` | Add signed payment orders, bank feedback and manual posting. Requires the statement module, SDK 2.1+ and Processing access. |

Both add-ons are free under AGPL-3.0-or-later. Live use requires a paid ISECure subscription. Tested with Bank Simulator. OP and Nordea still require live bank qualification.

## Connect a bank journal

1. In **Invoicing → Configuration → Journals**, open a EUR bank journal. Set **Bank Account Number** to the IBAN for this company and save the journal.
2. Ask your Odoo administrator for the **Data profile name** for this bank and journal. The administrator installs the credentials on the server. Keep passwords and API keys out of Odoo.
3. In **Invoicing → ISECure → Bank connections → New**, select the journal. Check the displayed IBAN, select the bank and enter the profile name and first booking date. If the IBAN is missing, update the journal and reselect it.
4. Confirm the local profile matches before saving. The saved account and profile are fixed. Enable access and choose **Check for statements** to test the actual login and listing. This does not import any files.

Administrators mount one private JSON file per connection in the absolute directory set by `ISECURE_PROFILES`. For example, the name `main_bank` selects `main_bank.json`. Limit read access to the Odoo service. Use the actual database, company ID, journal ID, unspaced IBAN and bank code (`simulator`, `osuuspankki` or `nordea`). Provision the six Data fields separately from any Admin login. Live connections also require `ISECURE_ENABLE_PRODUCTION=yes`.

```json
{
  "binding": {
    "database": "<database>", "company_id": 1, "journal_id": 2,
    "iban": "<IBAN>", "bank": "simulator"
  },
  "data": {
    "email": "<Data email>", "password": "<Data password>", "api_key": "<API key>",
    "company": "<company>", "name": "<contact>", "phone": "<phone>"
  }
}
```

## Try it locally

The Docker image installs the pinned Python SDK 2.2.0 release. See `PAYMENTS.md` for the separate Processing profile and simulator setup.

Install Docker with Compose v2, Python 3 and OpenSSL. Run from the repository root.

```sh
scripts/local test      # No ISECure account needed
scripts/local init      # Start the demo with a synthetic Finnish IBAN
scripts/local profile   # Enter dedicated simulator Data credentials
```

Open `http://127.0.0.1:18069/odoo`. Sign in as `admin` with the generated password file shown by init. Enable the simulator under **Invoicing → ISECure → Bank connections**.

- **Statements** — Check for statements, download queued files and review the Statement inbox before importing.
- **Payments** — On a confirmed SEPA order choose **Prepare for ISECure**. Review each payment and choose **Sign with PGP** on a configured connection. Use **Signing keys** to create, back up or restore your key. External signing remains available. Follow **Payment submissions**. A successful upload alone never posts payments.

See `PAYMENTS.md` for setup, signing, supported formats and recovery. Live uploads are off by default.
