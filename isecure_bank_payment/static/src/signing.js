/** @odoo-module **/
// SPDX-License-Identifier: AGPL-3.0-or-later
import { Component, onWillStart, onWillUnmount, useRef, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { _t } from "@web/core/l10n/translation";
import * as vault from "./vault";

async function review(xml, digest) {
    const bytes = Uint8Array.from(atob(xml), (c) => c.charCodeAt(0));
    if (await vault.sha256(bytes) !== digest) {
        throw new Error("Document changed");
    }
    const doc = new DOMParser().parseFromString(new TextDecoder("utf-8", { fatal: true }).decode(bytes), "application/xml");
    const text = (node, path) => node.querySelector(path).textContent;
    const rows = [];
    let cents = 0;
    for (const batch of doc.querySelectorAll("PmtInf")) {
        const date = text(batch, "ReqdExctnDt > Dt");
        for (const tx of batch.querySelectorAll("CdtTrfTxInf")) {
            const amount = text(tx, "Amt > InstdAmt");
            cents += Math.round(Number(amount) * 100);
            rows.push({
                id: text(tx, "PmtId > EndToEndId"), date, amount,
                name: text(tx, "Cdtr > Nm"), iban: text(tx, "CdtrAcct > Id > IBAN"),
                reference: Array.from(tx.querySelectorAll("RmtInf Ustrd, CdtrRefInf Ref"), (n) => n.textContent).join(" "),
            });
        }
    }
    if (!rows.length || !Number.isSafeInteger(cents) || cents !== Math.round(Number(text(doc, "GrpHdr > CtrlSum")) * 100)) {
        throw new Error("Invalid payment");
    }
    return { rows, total: (cents / 100).toFixed(2), debtor: text(doc, "DbtrAcct > Id > IBAN") };
}

export class Signing extends Component {
    static template = "isecure_bank_payment.Signing";
    static props = ["*"];

    setup() {
        this.orm = useService("orm");
        this.actions = useService("action");
        this.notify = useService("notification");
        this.password = useRef("password");
        this.confirm = useRef("confirm");
        this.file = useRef("file");
        this.payment = this.props.action.params?.payment;
        this.state = useState({ mode: "loading", keys: [], busy: false, error: "", notice: "", checked: false });
        onWillUnmount(() => { this.closed = true; this.clear(); });
        onWillStart(() => this.run(async () => {
            this.identity = await this.orm.call("isecure.payment", "signing_identity", []);
            await vault.initialize();
            if (this.payment) {
                this.doc = await this.orm.call("isecure.payment", "signing_review", [[this.payment]]);
                const parts = this.doc.parts ?? 1;
                if (!Number.isInteger(parts) || parts < 1 || parts > 6) {
                    throw new Error("Invalid payment size");
                }
                for (let part = 1; part < parts; part++) {
                    this.doc.xml += await this.orm.call("isecure.payment", "signing_part",
                        [[this.payment], this.doc.digest, part]);
                }
                this.summary = await review(this.doc.xml, this.doc.digest);
            }
            await this.refresh();
        }, _t("Cannot open signing. Check HTTPS, browser storage, the active company and your signing permissions.")));
    }

    clear() {
        for (const ref of [this.password, this.confirm, this.file]) {
            if (ref.el) {
                ref.el.value = "";
            }
        }
        this.state.checked = false;
    }

    change(mode, record = null) {
        this.clear();
        this.selected = record;
        this.state.error = this.state.notice = "";
        this.state.mode = mode;
    }

    async refresh() {
        this.state.keys = await vault.list(this.identity.scope);
        this.change(this.doc ? "sign" : "list");
    }

    async run(fn, error) {
        if (this.state.busy) {
            return;
        }
        this.state.busy = true;
        this.state.error = this.state.notice = "";
        try {
            await fn();
        } catch {
            if (this.state.mode !== "recorded") {
                this.state.error = error;
            }
            if (this.state.mode === "loading") {
                this.state.mode = "unavailable";
            }
        } finally {
            this.clear();
            this.state.busy = false;
        }
    }

    get assigned() {
        return this.state.keys.find((k) => k.fingerprint === this.doc?.fingerprint);
    }

    download(record, backup) {
        vault.download(record, backup);
    }

    submit() {
        const mode = this.state.mode;
        const password = this.password.el.value;
        const file = this.file.el?.files[0];
        if (mode === "generate") {
            if (password !== this.confirm.el.value || password.trim().length < 16) {
                this.clear();
                this.state.error = _t("Enter the same passphrase twice, at least 16 characters.");
                return;
            }
            return this.run(async () => {
                const record = await vault.generate(this.identity.name, password);
                this.change("verify", record);
                this.download(record, true);
            }, _t("Could not create an encrypted key. Check your browser settings."));
        }
        if (mode === "sign") {
            if (!this.state.checked || !this.assigned || this.doc.signed) {
                return;
            }
            return this.run(async () => {
                const bytes = Uint8Array.from(atob(this.doc.xml), (c) => c.charCodeAt(0));
                if (await vault.sha256(bytes) !== this.doc.digest) {
                    throw new Error("Document changed");
                }
                const signed = await vault.sign(this.assigned, password, bytes);
                if (this.closed) {
                    return;
                }
                const result = await this.orm.call("isecure.payment", "sign_payment",
                    [[this.payment], this.doc.digest, signed.signature, signed.publicKey]);
                this.doc.signed = true;
                this.change("recorded");
                this.state.notice = result.queued ? _t("Signature recorded. Payment queued.") : _t("Signature recorded. Waiting for other signers.");
                this.notify.add(this.state.notice, { type: "success" });
                await this.actions.doAction({ type: "ir.actions.act_window_close" });
            }, _t("Could not confirm signing. Check your passphrase and refresh payment status before trying again."));
        }
        return this.run(async () => {
            if (mode === "remove") {
                await vault.forget(this.identity.scope, this.selected, file, password);
            } else {
                const expected = this.selected?.fingerprint || this.doc?.fingerprint;
                await vault.restore(this.identity.scope, file, password, expected);
            }
            await this.refresh();
            this.state.notice = mode === "remove" ? _t("Local copy removed. Registration remains unchanged.")
                : _t("Backup verified. The encrypted key is available in this browser.");
        }, _t("Cannot verify this backup. Check the encrypted file, fingerprint and passphrase. Existing keys cannot be overwritten."));
    }
}

registry.category("actions").add("isecure.signing", Signing);
