#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-or-later
set -euo pipefail
cd "$(dirname "$0")/.."
dest="$PWD/isecure_bank_statement/static/lib"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
npm install --prefix "$work" --ignore-scripts --no-audit --no-fund esbuild@0.28.2 isecure-ts-client@6.1.0 axios@1.22.0
cd "$work"
cat > setup-entry.js <<'JS'
export { WSChannel } from "./node_modules/isecure-ts-client/dist/lib/isecure.class.js";
export { AxiosTransport } from "./node_modules/isecure-ts-client/dist/lib/transport.js";
JS
node_modules/.bin/esbuild setup-entry.js --bundle --platform=browser --target=es2022 --format=iife --global-name=ISECureSetupSDK --outfile="$dest/setup-sdk.js" --minify --metafile=inputs.json
python3 - "$dest" <<'PY'
import json,sys
from pathlib import Path
roots=set()
for entry in json.loads(Path("inputs.json").read_text())["inputs"]:
    if not entry.startswith("node_modules/"):
        continue
    root=next(p for p in Path(entry).parents if (p/"package.json").is_file() and (p/"LICENSE").is_file())
    roots.add(root)
with (Path(sys.argv[1])/"setup-sdk.LICENSE.txt").open("w") as out:
    for index, root in enumerate(sorted(roots)):
        if index:
            print(file=out)
        pkg=json.loads((root/"package.json").read_text())
        print(pkg["name"],pkg["version"],file=out)
        print((root/"LICENSE").read_text().rstrip(),file=out)
PY
