"""Install a local Data-only simulator profile without credentials on the command line."""

import json
from getpass import getpass
from pathlib import Path

folder = Path(".local")
binding = json.loads(
    next(
        line[8:]
        for line in (folder / "setup.log").read_text().splitlines()
        if line.startswith("BINDING=")
    )
)
if binding.get("bank") != "simulator" or binding.get("database") != "isecure_demo":
    raise SystemExit("Run local init for the simulator database first.")
target = folder / "secrets/simulator.json"
if target.exists():
    raise SystemExit("Profile already installed. Use a fresh demo for a different customer.")
print("Only use a dedicated gpgtest simulator Data account. No Admin access is needed.")
data = {
    key: getpass(f"Data {key}: ")
    for key in ("email", "password", "api_key", "company", "name", "phone")
}
if not all(value.strip() for value in data.values()):
    raise SystemExit("Missing profile field.")
with target.open("x", encoding="utf-8") as out:
    json.dump({"binding": binding, "data": data}, out)
print("Installed. Review the disclosure and enable the connection in Odoo.")
