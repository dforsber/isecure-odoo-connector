// SPDX-License-Identifier: AGPL-3.0-or-later
// Local Odoo demo only. Never submits payments or registers a key.
const { chromium } = require("playwright-core");
const { randomBytes } = require("node:crypto");
const { readFileSync } = require("node:fs");
const assert = require("node:assert/strict");

const url = "http://127.0.0.1:" + (process.env.ODOO_PORT || "18069");
assert.match(url, /^http:\/\/127\.0\.0\.1:\d+$/);
const pass = randomBytes(32).toString("base64url");
const loginPassword = readFileSync(process.env.DEMO_PASSWORD_FILE || ".local/admin-password", "utf8").trim();
let leaked = false;

async function fresh(browser) {
    const page = await browser.newPage({ acceptDownloads: true });
    page.setDefaultTimeout(20000);
    await page.route("**/*", (route) => {
        const req = route.request();
        const body = req.postData() || "";
        if (new URL(req.url()).origin !== url || body.includes(pass)
            || body.includes("PRIVATE KEY BLOCK") || req.url().includes(pass)) {
            leaked = true;
            return route.abort();
        }
        return route.continue();
    });
    await page.goto(url + "/web/login");
    await page.fill("#login", "admin");
    await page.fill("#password", loginPassword);
    await Promise.all([page.waitForURL(/\/odoo/), page.locator("button[type=submit]").first().click()]);
    await page.goto(url + "/odoo/action-isecure_bank_payment.keys");
    await button(page, "Generate signing key").waitFor();
    return page;
}

function button(page, name) {
    return page.getByRole("button", { name, exact: true });
}

async function download(page, name) {
    const awaited = page.waitForEvent("download");
    await button(page, name).click();
    const result = await awaited;
    return readFileSync(await result.path());
}

async function openFile(page, buffer, password, action) {
    await page.setInputFiles("#ise-backup", { name: "test.asc", mimeType: "application/pgp-keys", buffer });
    await page.fill("#ise-pass", password);
    await button(page, action).click();
}

async function run(browser) {
    let page = await fresh(browser);
    await button(page, "Generate signing key").click();
    await page.fill("#ise-pass", pass);
    await page.fill("#ise-repeat", pass + "x");
    await button(page, "Generate and download backup").click();
    await page.getByText("Enter the same passphrase", { exact: false }).waitFor();
    await page.fill("#ise-pass", pass);
    await page.fill("#ise-repeat", pass);
    const backup = await download(page, "Generate and download backup");
    assert(backup.toString().startsWith("-----BEGIN PGP PRIVATE KEY BLOCK-----"));
    const tampered = Buffer.from(backup);
    tampered[Math.floor(tampered.length / 2)] ^= 8;
    for (const [file, phrase] of [[backup, pass + "x"], [tampered, pass]]) {
        await openFile(page, file, phrase, "Verify and activate");
        await page.waitForFunction(() => document.getElementById("ise-pass")?.value === "");
        await page.getByText("Cannot verify this backup", { exact: false }).waitFor();
        assert.equal(await page.locator("#ise-pass").inputValue(), "");
    }
    await openFile(page, backup, pass, "Verify and activate");
    const pub = await download(page, "Export public key");
    assert(pub.toString().startsWith("-----BEGIN PGP PUBLIC KEY BLOCK-----"));
    assert((await download(page, "Back up encrypted key")).equals(backup));
    await page.reload();
    await button(page, "Remove local copy").click();
    await openFile(page, backup, pass, "Verify and remove");
    await page.getByText("Local copy removed.", { exact: false }).waitFor();
    await page.context().close();
    page = await fresh(browser);
    await button(page, "Restore or import").click();
    await openFile(page, backup, pass, "Restore key");
    assert((await download(page, "Export public key")).equals(pub));
    assert(!leaked);
    console.log("PASS encrypted backup, wrong password, tampering, persistence, removal, fresh restore and request inspection");
}

(async () => {
    const browser = await chromium.launch({ channel: "chrome", headless: true });
    try {
        await run(browser);
    } finally {
        await browser.close();
    }
})().catch((error) => {
    // Browser call logs can contain test input values. Never print them.
    console.error(error.name, error.stack.split("\n").filter((line) => line.includes("test_signing.cjs:")).join("\n"));
    process.exitCode = 1;
});
