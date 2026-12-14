# ISECure for Odoo 19 Community

**TL;DR** — Import Finnish bank statements through File Exchange. Generate SEPA files with ISECure Processing, sign in Odoo and send through File Exchange.

| Install | What it does |
| --- | --- |
| `isecure_bank_statement` | Review a EUR statement and import it into one bank journal. No outgoing payments. |
| `isecure_bank_payment` | Add signed payment orders, bank feedback and manual posting. Requires the statement module, SDK 2.1+ and Processing access. |
| `isecure_maventa` | Read Finnish supplier invoices and prepare draft bills for review. |
| `isecure_mobilepay` | Pair daily funds and fees reports and draft settlement entries. |
| `isecure_reconciliation` | Shared receipts and exact payment matching. Installs OCA Account Reconcile. |

These add-ons are free under AGPL-3.0-or-later. Live use requires a paid ISECure subscription. Tested with Bank Simulator. OP and Nordea still require live bank qualification.

## Guided setup

As an accounting administrator, open **Invoicing → ISECure → ISECure Setup**. This entry point belongs to the shared statement module. Use a secure browser over HTTPS or loopback. A host may disable individual services.

1. Choose the service and an unused EUR journal. For a first test, choose **Bank Simulator · gpgtest**. Select the option to create a simulator journal on success, or have a user with journal and bank account permissions create it first. Use the synthetic IBAN `FI2112345600000785`. For Maventa choose a purchase journal. For MobilePay choose a general journal. Neither provider requires a bank certificate.
2. Use **Connect existing Data account** if your service is already enrolled. Otherwise register or sign in as Admin, complete the requested verification, and save the new tenant API key in a password manager. Registration alone does not include service activation. Use an authorized Web Services ID and activation code for Nordea or OP. Use the provider's own credentials for Maventa or MobilePay. Select one authorized ledger for MobilePay. Skip enrollment if already configured.
3. Register a separate Data account for the tenant or use an existing one. Review the company, environment and journal. **Test and connect** checks a listing or provider readiness before saving access. No files are downloaded by this test. Configure the invoice or settlement source separately. Automatic collection stays off.
4. To change the Data credentials, reopen Setup and choose **Reconnect**. **Disconnect** on a managed connection removes its saved Data access from this database and stops collection. It retains accounting history. Revoke remote credentials separately in ISECure if necessary.

If you receive two codes, enter the newest one. **Verify code** lets you retry a rejected SMS, email or authenticator code on the same screen. **Restart verification** signs in again and may send another code. If you have closed the wizard, sign in as Admin or choose **Connect existing Data account** and check **Finish verification of an existing Data account first**. Use the original API key. Do not register twice.

The browser uses the bundled ISECure JS SDK for interactive Admin login, MFA and enrollment. It sends these directly to the selected ISECure service. Odoo receives only the Data details needed for later work. Use separate passwords. The server encrypts the Data credentials in the database with a locally generated key outside the filestore. Ensure all workers share persistent Odoo data storage and protect and back up the key separately. Database exports alone cannot restore access. Keep HTTP bodies out of logs. This setup does not configure payment authorization, Processing profiles or signing permissions.

## Practice with supplier invoices and MobilePay

Use an isolated Finnish EUR test company. Practice entries are ordinary accounting records. Keep them out of your real books.

1. Create a new simulator connection as described below. Select practice dataset `42`, the simulator IBAN `FI2112345600000785` and start date `2026-08-10`. Leave the practice dataset empty for ordinary bank traffic. The choice is fixed after saving.
2. Create one supplier contact with Company Registry `SIM-SELLER`. In **ISECure → Maventa bills** select the connection, buyer `SIM-BUYER`, a purchase journal, a default expense account and a tax-exclusive 25.5% purchase tax.
3. Under **MobilePay settlements** enter `90000421,90000422,90000423`. Choose a general journal, two distinct current asset accounts for payout clearing and sales receipts, and a fee expense account. Enable reconciliation on payout clearing. Match sales receipts to separately booked sales and refunds.
4. Enable each source and choose **Import for review**. Check four draft bills and fifteen draft settlements under **Provider documents**. Review and post them in Odoo. Nothing here initiates a payment. Captures and refunds offset sales receipts, while fees are expensed once. Empty reporting days have receipts only.
5. Check statements, download until the queue is empty, then review and import in date order. Use the bank connection’s match button after posting. Optional automatic matching runs on statement import. It requires a unique structured Finnish or RF reference, one open posted counterpart, compatible dates and the exact signed EUR balance. Existing OCA proposals and partial or ambiguous matches need review.

Each practice dataset contains 28 bank statements, four invoices and 84 pairs of daily reports. Available seeds are `0, 1, 11, 42, 100, 101, 755, 2026, 32768, 65535`. Ledger IDs vary by seed. Each provider practice import downloads one bundle via the simulator route. The connector checks the seed, format, counts, provider names, duplicate references and content hashes before using that provider’s documents. Statement discovery and downloads still exercise the ordinary file queue. The replay runner in `scripts/check_providers.py` expects generated synthetic seed directories, a disposable database named `ise_provider_test` and a Finnish chart. It checks hashes and replays the SDK responses without using credentials.

**Scope** — Delivered Finnish EUR bills use the default purchase tax unless you enter a split under **Maventa bills → VAT splits**. Copy the supplier Business ID, document number, positive net amounts, expense accounts and purchase taxes from the original. Negative net and total amounts create draft supplier credit notes. Tick Credit note for each split on these documents. Credits are never matched automatically. File Exchange supplies totals without line taxes or an explicit credit flag. Check the original, including document type, before posting. Handle positive-signed credits manually. A mismatch stops the import. MobilePay expects complete daily funds and fees pairs with zero opening and closing balances, same-day refunds and at most one payout per ledger. Changed documents, missing pages, unsupported activity or inconsistent totals stop the import. Keep records for repeat detection. Live use requires separate qualification and explicit server-side opt-in with a top-level `"providers": ["maventa", "mobilepay"]` in the journal-bound Data profile, service entitlements and live access enabled. Never use live credentials for practice.

### Read received Maventa invoices with banking off

Set `ISECURE_ENABLE_MAVENTA_READ=yes`, `ISECURE_ENABLE_PRODUCTION=no` and `ISECURE_ENABLE_PAYMENT_UPLOADS=no` on the Odoo server. The journal's Data profile must explicitly list `"providers": ["maventa"]`. Use a Data account with only the required Maventa read permission. Select the matching production journal and bank, enable the connection and Maventa source, and keep scheduled bank downloads off. Use **Maventa bills → Import for review**. This option enables the Maventa reader alone.

## Alternative for administrator-managed bank profiles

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
scripts/local setup     # Fresh isolated Finnish company without a connection
```

Open `http://127.0.0.1:18069/odoo`. Sign in as `admin` with the generated password file shown by init. Open **Invoicing → ISECure → ISECure Setup**. Use `scripts/local start` to resume. The separate `scripts/local init` and `scripts/local profile` path remains available for demos using an administrator-mounted profile.

- **Statements** — Check for statements, download queued files and review the Statement inbox before importing.
- **Payments** — On a confirmed SEPA order choose **Prepare for ISECure**. Review each payment and choose **Sign with PGP** on a configured connection. Use **Signing keys** to create, back up or restore your key. External signing remains available. Follow **Payment submissions**. A successful upload alone never posts payments.

See `PAYMENTS.md` for setup, signing, supported formats and recovery. Live uploads are off by default.
