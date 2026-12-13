# ISECure for Odoo 19 Community

**TL;DR** — Download Finnish bank statements through the ISECure File Exchange API, review them in Odoo and approve each journal import. Reconciliation stays manual. The connector never sends payments.

Supports one EUR statement per `camt.053.001.02` file. Tested with Bank Simulator. Live access is off by default. Verify OP and Nordea with your bank before live use.

## Try it locally

Install Docker with Compose v2, Python 3 and OpenSSL. Run from the repository root.

```sh
scripts/local test      # No ISECure account needed
```

For the interactive demo, use a Bank Simulator Data account and its test IBAN.

```sh
scripts/local init      # Enter the test IBAN and start Odoo
scripts/local profile   # Enter simulator Data credentials
```

1. Open `http://127.0.0.1:18069/odoo`. Sign in as `admin` using the password file shown by `init`.
2. Go to **Invoicing → ISECure → Bank connections**. Open the simulator, enable **Allow access to ISECure** and save.
3. Choose **Check for statements**, then **Download queued files**. Review each file in **Statement inbox** before importing.

The add-on is free under AGPL-3.0-or-later. Live use requires a paid ISECure File Exchange subscription.
