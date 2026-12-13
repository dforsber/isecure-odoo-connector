"""Collect simulator files after explicit Odoo opt-in. Never post to a journal."""

from hashlib import sha256
import base64

if env.cr.dbname != "isecure_demo":
    raise SystemExit("Wrong database.")
conn = (
    env["isecure.bank.connection"]
    .with_user(env.ref("base.user_admin"))
    .search([("profile", "=", "simulator")])
)
if len(conn) != 1 or conn.bank != "simulator" or not conn.enabled:
    raise SystemExit("First review and enable the Bank Simulator connection in Odoo.")
before = conn.last_check
conn.action_check()
env.cr.commit()
if not conn.last_check or conn.last_check == before:
    raise SystemExit(conn.last_result)
print(conn.last_result)
if conn._pending():
    conn.action_download()
    env.cr.commit()
if not conn.file_ids:
    raise SystemExit("No statement available yet. Check simulator enrollment and retry later.")
for delivery in conn.file_ids:
    if delivery.issue and delivery.state != "duplicate":
        raise SystemExit(delivery.issue)
    if delivery.state == "pending":
        raise SystemExit("Files remain queued. Run this check again.")
    if sha256(base64.b64decode(delivery.original, validate=True)).hexdigest() != delivery.digest:
        raise SystemExit("Original content failed the integrity check.")
    print(delivery.state, "bookings", delivery.line_count, "digest verified")
