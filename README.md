# ISECure for Odoo 19 Community

**TL;DR** — Import Finnish bank statements through File Exchange. Generate SEPA files with ISECure Processing, sign in Odoo and send through File Exchange.

| Install | What it does |
| --- | --- |
| `isecure_bank_statement` | Review a EUR statement and import it into one bank journal. No outgoing payments. |
| `isecure_bank_payment` | Add signed payment orders, bank feedback and manual posting. Requires the statement module, SDK 2.1+ and Processing access. |
| `isecure_maventa` | Review Finnish customer invoices, track delivery, and import supplier bills and credits. |
| `isecure_mobilepay` | Draft daily settlements and optionally collect invoice payments via Vipps ePayment. |
| `isecure_reconciliation` | Shared receipts, exact matching and manual payment splits. Installs OCA Account Reconcile. |
| `isecure_vero` | Prepare and verify Finnish VAT returns with a synthetic company in Vero test. |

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

**Summary import** — Delivered Finnish EUR bills use the default purchase tax unless you enter a split under **Maventa bills → VAT splits**. Copy the supplier Business ID, document number, positive net amounts, expense accounts and purchase taxes from the original. Negative net and total amounts create draft supplier credit notes. Tick Credit note for each split on these documents. Credits are never matched automatically. File Exchange supplies totals without line taxes or an explicit credit flag. Check the original, including document type, before posting. Handle positive-signed credits manually. A mismatch stops the import. MobilePay expects complete daily funds and fees pairs with zero opening and closing balances, same-day refunds and at most one payout per ledger. Changed documents, missing pages, unsupported activity or inconsistent totals stop the import. Keep records for repeat detection. Live use requires separate qualification and explicit server-side opt-in with a top-level `"providers": ["maventa", "mobilepay"]` in the journal-bound Data profile, service entitlements and live access enabled. Never use live credentials for practice.

### Two-way Maventa candidate for Odoo 19

This version adds a reviewed Finnish B2B workflow. The released SDK 2.2 remains suitable for summary reads. Sending requires the 2.3 candidate, an upgraded File Exchange service and a Maventa Data account with explicit `invoice.send` permission. Qualify against Stage before enabling live traffic. The simulator does not submit Maventa invoices.

1. Connect the Maventa Data account to a dedicated EUR purchase journal. In **ISECure → Maventa bills**, enter the active company’s Finnish Business ID. Use the same ID in Company Registry. Set the company and counterparty Peppol addresses to scheme 0216 and the corresponding Finnish OVT number.
2. To import XML, select **Import Peppol lines and embedded PDFs**, then choose exactly one purchase tax per supported positive VAT rate. Review draft bills and negative-total supplier credits. The importer converts Finnish VAT IDs to registry IDs. For an internal Peppol credit that fully offsets the referenced invoice, Maventa can report zero due and only the VAT in its summary. Structured import checks the original XML, the full prepaid amount and the billing reference before accepting this case. Summary-only import cannot resolve it. The importer keeps each net line as quantity one and checks VAT subtotals. It stores the XML and up to ten embedded PDFs. Document-level discounts, zero-rate tax categories and external files require manual review. Summary mode and manual allocations remain available.
3. For sales, set `ISECURE_ENABLE_PRODUCTION=yes` and `ISECURE_ENABLE_MAVENTA_SEND=yes` only on a server approved for live service. Enable sending on one source and enter the enrolled Maventa company UUID. Select the optional Odoo PDF before previewing. Combined XML size is limited to 2 MiB.
4. As Accounting Manager, open a posted EUR sales invoice or credit note and select **Maventa**. Sales invoices need a trusted seller IBAN, due date and Finnish or RF payment reference. Check the recipient, amount and downloadable XML. Leaving the preview sends nothing. **Approve and send** authorizes electronic delivery only.
5. Reopen **ISECure → Maventa deliveries**. Resume an approved copy only if submission has never started. For **Unconfirmed** or **Pending**, use **Check delivery**. Never resend an uncertain invoice. Verify its UUID in Maventa. Review failures there before correcting the document. Delivery does not settle a receivable.

### Read received Maventa invoices with banking off

Set `ISECURE_ENABLE_MAVENTA_READ=yes`, `ISECURE_ENABLE_PRODUCTION=no` and `ISECURE_ENABLE_PAYMENT_UPLOADS=no` on the Odoo server. The journal's Data profile must explicitly list `"providers": ["maventa"]`. Use a Data account with only the required Maventa read permission. Select the matching production journal and bank, enable the connection and Maventa source, and keep scheduled bank downloads off. Use **Maventa bills → Import for review**. This option enables the Maventa reader alone.

## Background processing in the candidate

Use Odoo 19 scheduled actions on a server with cron enabled. The hosted service also needs its private scheduler. In developer mode, open **Settings → Technical → Automation → Scheduled Actions** and filter for **ISECure**.

| Task | Default interval | What happens |
|---|---|---|
| Collect statements for review | Hourly, initially inactive | Enable the scheduled action and **Check automatically** on the bank connection. The first run saves references. Subsequent runs download already queued files. Review each statement before importing. |
| Collect Maventa drafts | 15 minutes | In **ISECure → Maventa bills**, enable **Collect draft bills automatically**. New invoices take priority while previous references rotate through later checks. Review the drafts and any skipped invoices. |
| Check Maventa delivery status | 15 minutes | Enable **Check delivery status automatically** on a dedicated Maventa connection. Only pending and unconfirmed submissions are checked. No invoices are sent. |
| Collect payment feedback | Hourly | Retrieves reports for outstanding and recent uploads. Check **Payment submissions** for rejections, conflicts and unconfirmed payments. |
| Send approved payment files | After approval and every 5 minutes | Only signed, queued payments with still-valid approval can be submitted. This action can move real money. An uncertain upload needs investigation and will never be scheduled for resubmission. |

The Maventa switches start off. Summary collection also works with a bank profile explicitly enrolled for Maventa reads. Structured imports require a dedicated Maventa source. Each automatic pass checks at most five documents per source. A malformed document leaves other valid drafts intact. A failed session rolls back the source batch. **Listed invoices needing review** counts unresolved problems still present in the listing. Use **Import for review** for details. Corrections are checked again on subsequent passes.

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

## Vipps MobilePay invoice links

Accounting managers can use a separate Vipps ePayment wallet agreement alongside settlement reports. Configure a dedicated MobilePay connection and enable invoice links on exactly one settlement source per company. Enter its sales unit number (MSN), mode and separate sales receipts and payout clearing accounts. Simulator credentials cannot authorize wallet payments.

On the server set ISECURE_MOBILEPAY_DIR to a protected absolute directory. Provide an owner-only JSON file named `<database>-<company id>-<MSN>-<mode>.json` with client_id, client_secret, subscription_key and return_origin (the public HTTPS origin of this Odoo site, without a trailing slash). Set ISECURE_MOBILEPAY_TEST_DB to the exact disposable database name for test mode. Test postings affect its books. Live mode requires both ISECURE_ENABLE_PRODUCTION=yes and ISECURE_ENABLE_MOBILEPAY_LINKS=yes. Odoo needs direct HTTPS access to the matching Vipps API. Private deployments need separate routing and profile provisioning.

1. On a posted open EUR customer invoice choose **Vipps MobilePay**. Check the balance, mode and merchant. Choose **Create link** and share the short-lived URL privately when the customer is ready. This does not send email or offer a permanent payment link.
2. Open **Vipps MobilePay links** again and choose **Check status**. A browser return never proves payment. Cancel unused requests or start a new one from the invoice after confirmed expiry or cancellation. If a response is missing, check status and the merchant portal before acting.
3. After delivery, **Capture** the full authorization, then **Post receipt** to clear the receivable against sales receipts. The daily settlement moves receipts to payout clearing. Match only the net payout to the bank.
4. **Refund** returns the entire capture. **Reverse receipt** reopens the invoice if the receipt was posted. Handle credit notes separately. Partial amounts need manual review. There is no automatic capture, web shop checkout or background status polling.

## Partial and combined payments

On a bank connection use **Allocate bank payment** for an imported open EUR line. Select the posted Maventa bills of one supplier or Vipps MobilePay payouts from one source and clearing account. Enter a positive amount against each document, including any partial amounts. Record the remittance evidence for combined payments or differing references. Review that the remainder is zero and confirm. OCA posts the reconciliation and leaves any unpaid document balance open. Reopen this action for each additional transfer.

Automatic matching remains exact only. Duplicated references, credits, prior OCA proposals, mixed suppliers, foreign currencies and instalment terms need review. Use standard OCA reconciliation for situations outside this workflow. The manual allocation action makes no external API calls.

## Vero VAT test service

Install ISECure Vero VAT Test only in a disposable database with the Finnish chart, EUR, a synthetic company and its own Vero test Business ID in Company Registry. This app supports monthly, calendar quarterly and annual periods from 2025 onward. It excludes delegated filing, VAT relief, cash basis, triangular transactions and unrecognized tags. Review all source postings and any untagged transactions separately. Only test data is allowed.

Set ISECURE_VERO_TEST_DB to the exact database name and ISECURE_VERO_TEST_DIR to a protected absolute directory. Use the prefix `<database>-<company id>-<test Business ID>` with three files. The .crt holds the test client certificate chain in PEM format, .key its owner-only PEM private key and .json the owner-only profile with synthetic set to true and software_key set to the registered 40-character test software key. The server targets the FIS test service under https://apitest.vero.fi/FIS/Return/SAT/Test/ and uses fixed synthetic contact details. Check the current service address, test identity and certificate in the Vero developer portal before qualification. The public sandbox only supplies examples.

1. Choose **ISECure → Prepare test VAT**. Pick the last date and frequency. Confirm no activity explicitly for an empty period. Resolve drafts, unknown taxes and missing purchase bases before continuing.
2. Check each tax amount, period and net total against the Finnish VAT report. **Approve figures** freezes the selection. **Submit to Vero test** queues the approved return after commit. If the books change, discard it and prepare a new version.
3. Reopen **Vero test returns**. Only a valid receipt confirms delivery. Use **Check filed return** until processing finishes and the filed amounts match. For an unknown outcome, check directly with Vero before any further filing. For a rejection, review the error code and prepare again.
4. **Prepare correction** on the latest verified record creates a full replacement. Choose a reason, check the revised figures, approve and submit again. Both receipts remain available.

For an offline check, install the six modules in an isolated Odoo 19 database and run their post-install tests. To test transaction boundaries, use a separate empty database named isecure_disposable_vat with the Vero app installed. Set ISECURE_OFFLINE_TEST=yes and feed the repository's check_vero_test.py to the Odoo shell in that database. It commits synthetic data and simulates provider replies.
