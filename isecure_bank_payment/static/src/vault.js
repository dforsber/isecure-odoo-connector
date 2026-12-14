/** @odoo-module **/
// SPDX-License-Identifier: AGPL-3.0-or-later
// No network, Odoo RPC, localStorage or secret-bearing component state.
import { loadJS } from "@web/core/assets";

export async function initialize() {
    if (!window.isSecureContext || !crypto.subtle || !window.indexedDB) {
        throw new Error("Secure context required");
    }
    await loadJS("/isecure_bank_payment/static/lib/openpgp/openpgp.min.js");
}

export async function sha256(bytes) {
    const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
    return Array.from(hash, (byte) => byte.toString(16).padStart(2, "0")).join("");
}

export async function generate(name, passphrase) {
    if (passphrase.trim().length < 16 || passphrase.length > 512) {
        throw new Error("Passphrase length");
    }
    const { privateKey } = await window.openpgp.generateKey({
        type: "rsa", rsaBits: 3072, userIDs: [{ name }], passphrase,
        subkeys: [], format: "armored", config: { s2kIterationCountByte: 255 },
    });
    return inspect(privateKey);
}

function protectedPacket({ keyPacket: packet }) {
    const { hash, symmetric } = window.openpgp.enums;
    return !packet.isDecrypted() && packet.s2kUsage === 254
        && packet.symmetric === symmetric.aes256 && packet.s2k?.type === "iterated"
        && packet.s2k.c >= 224
        && [hash.sha256, hash.sha384, hash.sha512].includes(packet.s2k.algorithm);
}

async function inspect(armor, stored = false) {
    if (typeof armor !== "string" || armor.length > 128 * 1024 ||
        !/^-----BEGIN PGP PRIVATE KEY BLOCK-----[\s\S]+-----END PGP PRIVATE KEY BLOCK-----\s*$/.test(armor)
        || armor.split("-----BEGIN").length !== 2) {
        throw new Error("Invalid backup");
    }
    const keys = await window.openpgp.readPrivateKeys({ armoredKeys: armor });
    const key = keys[0];
    const info = key.getAlgorithmInfo();
    if (keys.length !== 1 || key.keyPacket.version !== 4 || info.algorithm !== "rsaEncryptSign"
        || ![3072, 4096].includes(info.bits)
        || !key.getKeys().every(protectedPacket)
        || (!stored && (await key.getSigningKey()).getFingerprint() !== key.getFingerprint())) {
        throw new Error("Unsupported key");
    }
    const expiry = await key.getExpirationTime();
    return {
        fingerprint: key.getFingerprint().toUpperCase(),
        expiry: expiry instanceof Date ? expiry.toISOString().slice(0, 10) : null,
        armor: key.armor(), publicKey: key.toPublic().armor(),
    };
}

export async function sign(record, passphrase, bytes) {
    const pgp = window.openpgp;
    const locked = await pgp.readPrivateKey({ armoredKey: record.armor });
    if (!passphrase || locked.getFingerprint().toUpperCase() !== record.fingerprint || locked.isDecrypted()) {
        throw new Error("Locked key required");
    }
    const key = await pgp.decryptKey({ privateKey: locked, passphrase });
    const message = await pgp.createMessage({ binary: bytes });
    const signature = await pgp.sign({ message, signingKeys: key, detached: true });
    const result = await pgp.verify({
        message, signature: await pgp.readSignature({ armoredSignature: signature }),
        verificationKeys: locked.toPublic(),
    });
    await result.signatures[0].verified;
    return { signature, publicKey: locked.toPublic().armor() };
}

function transaction(scope, operation) {
    return new Promise((resolve, reject) => {
        const request = indexedDB.open("isecure:signing:v1:" + JSON.stringify(scope), 1);
        request.onupgradeneeded = () => request.result.createObjectStore("keys");
        request.onerror = () => reject(new Error("Cannot open storage"));
        request.onsuccess = () => {
            const db = request.result;
            try {
                const tx = db.transaction("keys", "readwrite");
                const query = operation(tx.objectStore("keys"));
                tx.oncomplete = () => resolve(query.result);
                tx.onabort = () => reject(new Error("Cannot update storage"));
            } catch {
                reject(new Error("Cannot access storage"));
            } finally {
                db.close();
            }
        };
    });
}

export async function list(scope) {
    const records = await transaction(scope, (store) => store.getAll());
    return Promise.all(records.map((armor) => inspect(armor, true)));
}

export async function restore(scope, file, passphrase, expected) {
    if (!file || file.size > 128 * 1024 || passphrase.trim().length < 16) {
        throw new Error("Invalid backup or passphrase");
    }
    const record = await inspect(await file.text());
    if (expected && record.fingerprint !== expected) {
        throw new Error("Unexpected fingerprint");
    }
    // Prove possession and usability before activating a restored key.
    await sign(record, passphrase, crypto.getRandomValues(new Uint8Array(32)));
    await transaction(scope, (store) => store.add(record.armor, record.fingerprint));
    return record;
}

export async function forget(scope, record, file, passphrase) {
    if (!file || file.size > 128 * 1024) {
        throw new Error("Backup required");
    }
    const backup = await inspect(await file.text());
    if (backup.fingerprint !== record.fingerprint) {
        throw new Error("Wrong backup");
    }
    await sign(backup, passphrase, crypto.getRandomValues(new Uint8Array(32)));
    await transaction(scope, (store) => store.delete(record.fingerprint));
}

export function download(record, secret) {
    const blob = new Blob([secret ? record.armor : record.publicKey], { type: "application/pgp-keys" });
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = "isecure-" + record.fingerprint + (secret ? "-encrypted-backup.asc" : "-public.asc");
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 60000);
}
