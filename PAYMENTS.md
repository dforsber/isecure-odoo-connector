# Payment setup and recovery

## Install

Use self-hosted Odoo 19 Community with ISECure Python SDK 2.3.0. Install the pinned wheel with `python -m pip install -r requirements.txt` or rebuild the Docker image with `docker compose build odoo`. Restart Odoo and upgrade both add-ons before preparing new orders.
The Dockerfile pins the tested OCA sources. The statement module needs the OCA CAMT importer.
The optional payments module adds OCA Payment Mode, Payment Order, PAIN Base and SEPA Credit Transfer.
Upgrade the statement module to 19.0.1.1.0 or later before installing the payment module.
Use a test database first. OCA's SEPA Credit Transfer module conflicts with Enterprise account_sepa.

1. Configure a EUR bank journal with a Finnish IBAN, bank BIC and correct outstanding payment account. Supply company and beneficiary names, cities and countries. Verify each beneficiary account before trusting it.
2. Select **SEPA Credit Transfer to suppliers** on the journal and create a fixed payment mode for it. Processing selects the XML version. Leave the OCA manual export format unchanged.
3. Give authorized operators Accounting Manager, the accounting rights needed for posting and OCA Accounting / Payments. Grant **ISECure payment approval** separately to designated approvers. The isolated demo grants these to its local administrator.
4. Bind an enabled ISECure bank connection to the same company and journal. Use a Data account restricted to this connection. Configure enrollment, authorized public keys and the bank's PGP policy separately through ISECure administration. Never put Admin credentials or private keys in Odoo.
5. For a test use a provisioned Bank Simulator connection with synthetic data, its assigned IBAN and test keys. The local demo uses the test endpoint and has no live switches. Use a separate Compose project and database for each independent demo.

## Signing keys and recovery

Install GnuPG 2.4 with `gpg` on the Odoo service PATH. The pinned Docker image already includes it. Browser signing requires HTTPS or local loopback, IndexedDB and a trusted Odoo installation. The app serves its own copy of OpenPGP.js and runs it in the browser. Anyone able to change that JavaScript could capture a passphrase or substitute payment details. Use independent external signing if your organization cannot trust the server, installed modules or browser extensions.

1. Choose the active company, then **Invoicing → ISECure → Signing keys → Generate signing key**. Each signer uses a personal Odoo account. Choose a long random passphrase (minimum 16 characters). Save it in a password manager.
2. Save the encrypted OpenPGP backup in an access-controlled vault independent of the browser and passphrase. Reopen that file and enter the passphrase to activate the key. Test **Restore or import** in a clean browser and compare the entire fingerprint. Remove unnecessary download copies. There is no passphrase reset.
3. Choose **Export public key**. Give the administrator only the public file ending in `-public.asc`. Check the full fingerprint in a separate trusted channel. Never give anyone the encrypted backup or passphrase.
4. The administrator registers that public key for authorization with ISECure Admin and sets the bank's signature count and any mandatory signers. Mirror those requirements in the connection's server profile before preparing a payment. The Data login cannot assign signing authority. ISECure checks its own policy on every upload.
5. To rotate a key, create and verify the replacement first. Reconcile outstanding uploads, cancel unsent drafts and update both the ISECure registration and server profile before preparing new orders. **Remove local copy** verifies the backup before removal. Removing a local copy does not revoke a key. For loss or compromise, block the affected uploads and revoke the key in ISECure immediately.

The encrypted key is stored in this browser under the Odoo origin, database, company and user. This separation avoids accidental mixing on shared installations. Use a separate OS/browser profile for each person. Browser clearing or device loss requires the backup. The portable backup retains the public identity in readable form. Import supports protected, armored OpenPGP v4 RSA 3072/4096 primary signing keys with AES-256 and iterated SHA-2 S2K (encoded count 224 or higher). Newly generated keys use RSA 3072 and encoded count 255. Existing keys are never overwritten.

## Payment settings in Odoo

Use an active account with a supported SEPA profile connected through ISECure Setup. Ask your Odoo administrator to grant the person managing the connection **Accounting Manager**, **Payments** and **ISECure payment setup**. Grant **ISECure payment approval** separately to designated signers who also have Accounting Manager and Payments access.

You need Processing access and an active export profile for this debtor. Ask your ISECure administrator for its ID. Checking an ID reads the current agreement. Creating a new agreement remains an administrator task.

1. In **Invoicing → ISECure → Bank connections**, open the bank connection and choose **Payment settings**. Check the IBAN and make sure the journal’s bank has a BIC.
2. Enter the existing Processing profile ID for messages, references or both. Copy the two file type labels from your bank agreement. For OmaSp and Säästöpankki check that the Processing profile uses the nine-character service ID from your outgoing payments agreement.
3. Add each signer and the full public fingerprint shown in Signing keys. Mark mandatory signers and choose how many distinct signatures the bank requires. Register those public keys through ISECure Admin separately.
4. Choose **Check profiles**. Review the retrieved revisions, journal and signers. **Save payment settings** verifies them again. It creates no payment. Changing the Data account clears its saved settings. Resolve outstanding submissions before changing policies.

If the button is missing, check your setup permission, active company and connection. The button appears on enabled payment-capable connections created through ISECure Setup. The simulator uses a separate test workflow. After saving, continue to **Submit a payment**. The two file-based sections below are for installations managed by the server operator.

## File-based connections only · signing

Add a top-level `signing` object to the existing protected server profile. Replace the illustrative user IDs and uppercase 40-character primary fingerprints. The dialog displays both values. This example requires any two signers, including user 12.

```json
{
  "signing": {
    "users": {
      "12": "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
      "15": "BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB",
      "19": "CCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCC"
    },
    "count": 2,
    "required": ["12"]
  }
}
```

Open **Payment submissions → Sign with PGP**. Compare the debit account and every recipient, IBAN, reference, amount and execution date against the invoices. Confirm and sign. GnuPG verifies the signature over the exact XML against the assigned fingerprint in an isolated temporary keyring. Odoo records the user, time, fingerprint and file digest. The final required signature queues the file automatically. If the result is unclear, refresh the submission and verify delivery before taking further action.

The server refuses manual signature pasting for these payments. A policy change stops pending approvals. Previously executed payments can still be posted after a signer change. OCA manages payment orders and accounting. Processing generates the XML. File Exchange transports the approved file and retrieves bank reports.

## File-based connections only · Processing

1. Set up a production Data account with Processing access. Use `client.processing().configure_profile(...)` for the bank agreement and debtor settings. Use `list_profiles()` to find existing profiles. Keep each profile ID and revision together. Confirm the debtor IBAN, BIC, bank and currency against the journal.
2. Add the following object to the protected connection profile. Replace the placeholders with the returned UUIDs and decimal revision strings. Include only the formats you have configured. The connector uses the bank-specific Finnish SEPA profile matching the payment message type. Confirm the qualification status and bank acceptance separately.
3. Use trusted beneficiary accounts with BIC, name, street, city and country. Split orders by execution date and message type. Each structured payment needs one SCOR reference.

```json
{
  "processing": {
    "unstructured": {"profile_id": "<message profile UUID>", "profile_revision": "1"},
    "creditor-reference": {"profile_id": "<reference profile UUID>", "profile_revision": "1"}
  }
}
```

**Simulator qualification** uses synthetic data only. Preparation sends the order to production Processing even for a simulator connection. Use a disposable Processing identity with no bank access. Mount its short-lived Data `id_token` and separate `api_key` in a top-level `synthetic_processing` object in the same private profile. Start the isolated demo with `ISECURE_ENABLE_SYNTHETIC_PROCESSING=yes`. Keep both live switches off. Remove the temporary identity and flag after preparation. The simulator Data account handles upload and reports. Never reuse either identity across environments.

**Upgrade** the add-on before use. Review unsent files from the previous local generator, cancel them and prepare new orders. If any submission has been attempted, verify delivery before taking further action. Existing receipts and reports stay attached to the original file.

## Submit a payment

Create a vendor bill with the payment mode and supplier bank account. Post the bill and create its payment order. Check the execution date in Finland, then confirm the payments. Choose **Prepare for ISECure** instead of the standard manual file export. Preparation sends beneficiary, account and payment information to production Processing before signing. It creates, validates and finalizes an order, downloads the XML and checks the SHA-256 digest, schema and transfers. Odoo stores the exact bytes with their profile, order, revision and artifact IDs. An unchanged retry uses the same request key. Live uploads recheck the active profile before transmission. Never send the same order through two channels.

If browser signing is configured, follow the steps above. Otherwise use the external signing workflow below.

Review each beneficiary, amount, reference and execution date against the downloaded XML. The signer should independently check the actual document. Sign the original bytes outside Odoo. For example, each authorized signer can run the following command on their own workstation.

```sh
gpg --armor --detach-sign --local-user "$SIGNER_FINGERPRINT" "$PAYMENT_XML"
```

Paste the complete ASCII-armored signature blocks into **Approve signed file** and confirm. ISECure verifies the signatures and the bank-specific policy. Odoo checks the signature format and binds the reviewed document to its order and profile. Approval queues an upload and enables feedback collection. Live submission can move money.

## Follow the result

- **Approved** — A scheduled worker sends the frozen file. It runs on approval and every five minutes. Cancel only before an attempt. For a correction create a fresh order after cancellation.
- **Verify delivery** — A worker records the attempt before contacting the service. A timeout or crash can leave the outcome unknown. Check the message ID with the bank. Never retry by creating another order until the original outcome is known.
- **Awaiting bank report / Bank processing** — A receipt alone does not establish execution. Check the payment reports manually or wait for hourly collection. Odoo reads up to 20 unseen references per connection per run, including downloaded reports. It continues polling open items and checks recent attempts for seven days.
- **Review report / Rejected** — Inspect the bank's original report and resolve conflicting, partial or rejected payments with the bank. Never resend a whole partially executed batch. The connector does not automatically reverse posted entries or split rejected items.
- **Execution reported** — Verify the bank result. **Post and reconcile** posts the OCA payments and reconciles their source journal items. A bill can remain **In payment** until you match the bank statement.

The queue protects a single order in one database. Separate orders, restored backups and other upload channels can still duplicate payments. Disable the workers and disconnect credentials before cloning or restoring a database. Reconcile outstanding attempts with the bank before restarting.

## File-based connections only · server profile

Set `ISECURE_PROFILES` to an absolute, private directory. Mount one read-only UTF-8 JSON file named after each connection alias with a `.json` extension. Limit access to the Odoo service, for example mode 0600. Keep credentials outside Git. The local profile command writes the simulator file for you.

| JSON object | Fields |
| --- | --- |
| `binding` | Exact `database`, integer `company_id` and `journal_id`, uppercase `iban` without spaces and `bank` set to `simulator` or the supported File Exchange code in the README. |
| `data` | Non-empty strings for `api_key`, `company`, `email`, `name`, `password` and `phone`. |
| `payments` | For live payments only, use the bank's upload and feedback file type strings in `upload` and `feedback`. Configure agreement identifiers in Processing. |
| `processing` | Profile IDs and revisions by message type as shown above. |

The supported scope is ordinary EUR SEPA transfers with a message or a structured reference. Nordea, OP, Danske Bank, OmaSp, Säästöpankki and Ålandsbanken use pain.001.001.09 with pain.002.001.10 feedback. Aktia and POP Pankki use pain.001.001.03 with pain.002.001.03 feedback. Processing lists these profiles as experimental. For Danske Bank, OmaSp, Säästöpankki, Aktia and POP Pankki the proposed submission date is the Finnish banking day of preparation. If it changes before dispatch, review the order again and prepare a new file. Never resubmit an uncertain upload. The bank's file type labels can differ from XML versions. Confirm them with the bank. Qualify the exact output, remittance data and response formats for your agreement before enabling live access.

The simulator uses `https://ws-api.test.isecure.fi/v2`. Production connections use `https://ws-api.isecure.fi/v2`. Live access requires `ISECURE_ENABLE_PRODUCTION=yes`. Payment processing additionally requires `ISECURE_ENABLE_PAYMENT_UPLOADS=yes`. Keep both unset in test environments. Protect Odoo's database, filestore, backups and logs as financial records. The API also supports Maventa invoice data and Vipps MobilePay reports separately from these add-ons.

## Browser regression test

Start an isolated local demo using `scripts/local init` and install Chrome. The following test uses temporary browser profiles, a generated test passphrase and the local demo login. No bank access is needed.

```sh
npm install --prefix .local/browser-test --ignore-scripts --no-audit playwright-core@1.58.2
NODE_PATH="$PWD/.local/browser-test/node_modules" node scripts/test_signing.cjs
```

The test checks encrypted export, tampering, failed unlock, browser persistence, verified removal and recovery on a fresh browser. It also checks outgoing requests for unexpected destinations, private-key armor and the test passphrase.


## Optional large-file delivery

The 2.2 SDK adds encrypted transfers for enabled production banks. Keep `ISECURE_ENCRYPTED_TRANSFERS` unset with SDK 2.1.0. After upgrading the SDK and both modules and confirming bank support, set it to `yes` for the worker. The simulator is excluded. Production and payment permissions remain separate.

Payment XML is limited to 16 MiB. Signing review fetches parts of up to 3 MiB and verifies the reassembled file before signing. Statement and payment reports are limited to 32 MiB. Bank, profile and draft request limits still apply. The model hook `_get_http_session()` may return a fresh Requests session per operation. The connector closes it after logout.
