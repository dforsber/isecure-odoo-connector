# Payment setup and recovery

## Install

Use self-hosted Odoo 19 Community with the ISECure Python SDK from `requirements.txt`.
The Dockerfile pins the tested OCA sources. The statement module needs the OCA CAMT importer.
The optional payments module adds OCA Payment Mode, Payment Order, PAIN Base and SEPA Credit Transfer.
Upgrade the statement module to 19.0.1.1.0 or later before installing the payment module.
Use a test database first. OCA's SEPA Credit Transfer module conflicts with Enterprise account_sepa.

1. Configure a EUR bank journal with a Finnish IBAN, bank BIC and correct outstanding payment account. Supply company and beneficiary names, cities and countries. Verify each beneficiary account before trusting it.
2. Select **SEPA Credit Transfer to suppliers** on the journal and create a fixed payment mode for it. Set the payment method to `pain.001.001.09`. The demo selects v9. OCA may default to v3 elsewhere. A payment method is shared, so check other users before changing it.
3. Give authorized operators Accounting Manager, the accounting rights needed for posting and OCA Accounting / Payments. Grant **ISECure payment approval** separately to designated approvers. The isolated demo grants these to its local administrator.
4. Bind an enabled ISECure bank connection to the same company and journal. Use a Data account restricted to this connection. Configure enrollment, authorized public keys and the bank's PGP policy separately through ISECure administration. Never put Admin credentials or private keys in Odoo.
5. For a test use a provisioned Bank Simulator connection with synthetic data, its assigned IBAN and test keys. The local demo uses the test endpoint and has no live switches. Use a separate Compose project and database for each independent demo.

## Submit a payment

Create a vendor bill with the payment mode and supplier bank account. Post the bill and create its payment order. Check the execution date in Finland, then confirm the payments. Choose **Prepare for ISECure** instead of the standard manual file export. Never send the same order through two channels.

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

## Server profile

Set `ISECURE_PROFILES` to an absolute, private directory. Mount one read-only UTF-8 JSON file named after each connection alias with a `.json` extension. Limit access to the Odoo service, for example mode 0600. Keep credentials outside Git. The local profile command writes the simulator file for you.

| JSON object | Fields |
| --- | --- |
| `binding` | Exact `database`, integer `company_id` and `journal_id`, uppercase `iban` without spaces and `bank` set to `simulator`, `osuuspankki` or `nordea`. |
| `data` | Non-empty strings for `api_key`, `company`, `email`, `name`, `password` and `phone`. |
| `payments` | For live payments only, use the bank's upload and feedback file type strings in `upload` and `feedback`, plus `agreement` for debtor BANK. Nordea also needs `customer` for initiating party CUST. Preserve leading zeros. |

The supported scope is ordinary EUR SEPA v9 credit transfers and v10 payment reports. The bank's file type labels can differ from XML versions. Confirm them with the bank. OP checks the debtor BIC and a 9–11 character BANK identifier. Nordea checks the Finnish BIC, an 8–18 digit BANK identifier and the CUST identifier. These checks cover selected fields and XSD validity. Qualify the exact output, remittance data and response formats for your agreement before enabling live access.

The simulator uses `https://ws-api.test.isecure.fi/v2`. OP and Nordea use `https://ws-api.isecure.fi/v2`. Live access requires `ISECURE_ENABLE_PRODUCTION=yes`. Payment processing additionally requires `ISECURE_ENABLE_PAYMENT_UPLOADS=yes`. Keep both unset in test environments. Protect Odoo's database, filestore, backups and logs as financial records. The API also supports Maventa invoice data and Vipps MobilePay reports separately from these add-ons.
