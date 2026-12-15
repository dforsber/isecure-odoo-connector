/** @odoo-module **/
// SPDX-License-Identifier: AGPL-3.0-or-later
import { Component, onWillStart, onWillUnmount, useRef, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { loadJS } from "@web/core/assets";
import { useService } from "@web/core/utils/hooks";
import { _t } from "@web/core/l10n/translation";

const MODEL = "isecure.bank.connection";
const TEST = "https://ws-api.test.isecure.fi/v2";
const LIVE = "https://ws-api.isecure.fi/v2";
const SIM = "FI2112345600000785";
const CHALLENGES = [
  "needs_email_verification",
  "needs_phone_verification",
  "needs_mfa",
  "needs_mfa_selection",
];
const PROVIDERS = ["mobilepay", "maventa"];
const EMPTY_VERSION = "00000000-0000-0000-0000-000000000000";

export class Setup extends Component {
  static template = "isecure_bank_statement.Setup";
  static props = ["*"];

  setup() {
    this.orm = useService("orm");
    this.actions = useService("action");
    this.form = useRef("form");
    this.state = useState({
      step: "choose",
      bank: "simulator",
      journal: "",
      connection: "",
      busy: false,
      error: "",
      message: "",
      role: "data",
      status: "",
      method: "",
      methods: [],
      practice: false,
      start: "",
      register: false,
      existing: false,
      live: false,
    });
    onWillStart(async () => {
      this.options = await this.orm.call(MODEL, "setup_options", []);
      this.state.start = this.options.today;
    });
    onWillUnmount(() => {
      this.closed = true;
      this.clean();
    });
  }

  get current() {
    return this.options.connections.find((c) => c.id === Number(this.state.connection));
  }
  get channel() {
    return this.options.channels.find((c) => c.id === this.state.bank);
  }
  get journal() {
    if (this.state.journal === "new") return { id: 0, iban: SIM, name: _t("New Bank Simulator journal") };
    return this.current || this.options.journals.find((j) => j.id === Number(this.state.journal));
  }
  get available() {
    return this.options.journals.filter((j) => j.kind === this.channel.kind);
  }
  get bankHint() {
    if (this.channel.kind !== "bank" || this.current) return "";
    if (this.state.bank === "simulator") {
      if (this.journal && this.journal.iban !== SIM) {
        return _t("Choose the dedicated simulator journal. Keep the IBAN on your real bank journal unchanged.");
      }
      if (!this.options.simulator_new && !this.available.some((j) => j.iban === SIM)) {
        return _t("Ask an administrator for a separate, unused EUR bank journal with the test IBAN shown above. Reopen setup after it is saved.");
      }
    } else if (this.journal?.iban === SIM) {
      return _t("Select a real bank journal for this service. The test IBAN works only with Bank Simulator.");
    } else if (this.journal && !this.journal.iban) {
      return this.options.can_create_bank_account
        ? _t("Open Create or edit journals, select this journal and set Bank Account Number to its IBAN. Save and reopen setup.")
        : _t("Ask an administrator to set Bank Account Number to this journal’s IBAN, then reopen setup.");
    }
    return "";
  }
  get ready() {
    if (!this.journal || !this.channel.allowed || !this.state.start) return false;
    if (this.channel.kind !== "bank") return true;
    return this.state.bank === "simulator"
      ? this.journal.iban === SIM
      : !!this.journal.iban && this.journal.iban !== SIM;
  }
  get provider() {
    return PROVIDERS.includes(this.state.bank);
  }

  chooseConnection(ev) {
    this.state.connection = ev.target.value;
    this.state.bank = this.current?.bank || "simulator";
    this.state.journal = "";
    this.state.start = this.current?.start || this.options.today;
    this.state.practice = false;
  }
  chooseChannel(ev) {
    this.state.bank = ev.target.value;
    this.state.journal = "";
    this.state.practice = false;
  }
  editJournals() {
    return this.actions.doAction("account.action_account_journal_form");
  }

  async release() {
    const client = this.client;
    this.client = null;
    if (client?.session?.idToken) {
      try {
        await client.logout();
      } catch {
        /* Discard the local session even if offline. */
      }
    }
  }
  clean() {
    this.form.el?.reset();
    this.apiKey = null;
    this.phonePending = false;
    this.change = null;
    this.identity = null;
    this.data = null;
    this.release();
  }
  reset() {
    this.clean();
    Object.assign(this.state, {
      step: "choose",
      bank: "simulator",
      journal: "",
      connection: "",
      start: this.options.today,
      practice: false,
      error: "",
      message: "",
      status: "",
      register: false,
    });
  }
  move(step, message = "") {
    if (this.closed) return;
    this.form.el?.reset();
    Object.assign(this.state, { step, error: "", message });
  }
  async run(work) {
    if (this.state.busy) return;
    this.state.busy = true;
    this.state.error = "";
    try {
      await work();
    } catch {
      if (!this.closed) {
        this.state.error = _t(
          "The service could not confirm this step. Check access and verification. If you submitted a change, check its status before trying again.",
        );
      }
    } finally {
      this.state.busy = false;
    }
  }
  start() {
    if (!this.ready || (!this.state.journal && !this.current)) return;
    if (!window.isSecureContext || !window.crypto?.subtle) {
      this.state.error = _t("Open Odoo over HTTPS or loopback to set up a connection.");
      return;
    }
    this.move("account");
  }
  account(mode) {
    this.state.role = mode === "data" ? "data" : "admin";
    this.state.register = mode === "register";
    this.move("login");
  }

  revealKey(ev) {
    this.form.el.querySelector("[data-new-key]").type = ev.target.checked ? "text" : "password";
  }
  async submit() {
    const values = Object.fromEntries(new FormData(this.form.el));
    if (this.state.step === "choose") return this.start();
    return this.run(async () => {
      switch (this.state.step) {
        case "login":
          return this.login(values);
        case "challenge":
          return this.verify(values);
        case "key":
          return this.continueRegistration();
        case "enroll":
          return this.enroll(values);
        case "confirm":
          return this.save();
      }
    });
  }
  async login(v) {
    const { bank, role, register } = this.state;
    const key = this.apiKey || (register && role === "admin" ? "0" : v.key.trim());
    const identity = {
      company: v.company.trim(),
      name: v.name.trim(),
      phone: v.phone.trim(),
      email: v.email.trim(),
    };
    if (!key || Object.values(identity).some((x) => !x)) {
      this.state.error = _t("Complete all account fields.");
      return;
    }
    if (register && (v.password !== v.repeat || v.password.length < 20)) {
      this.state.error = _t("Enter the same strong password twice, at least 20 characters.");
      return;
    }
    this.form.el.elements.password.value = "";
    if (this.form.el.elements.repeat) this.form.el.elements.repeat.value = "";
    this.identity = identity;
    if (role === "data" && !register && !v.finish) {
      this.data = { ...identity, api_key: key, password: v.password };
      this.move("confirm");
      return;
    }
    await loadJS("/isecure_bank_statement/static/lib/setup-sdk.js");
    if (this.closed) return;
    const client = new window.ISECureSetupSDK.WSChannel({
      Company: identity.company,
      Name: identity.name,
      Email: identity.email,
      Phone: identity.phone,
      ApiKey: key,
      Password: v.password,
      Mode: role,
      Bank: bank,
      PublicKey: "",
      BaseUrl: bank === "simulator" ? TEST : LIVE,
    });
    this.client = client;
    if (register) {
      const result = await client.register();
      if (
        result.ResponseCode !== "00" ||
        !result.ApiKey ||
        result.ApiKey === "0" ||
        (key !== "0" && result.ApiKey !== key)
      )
        throw Error();
      this.apiKey = result.ApiKey;
      this.phonePending = /verify phone/i.test(result.ResponseText || "");
      if (role === "admin") {
        this.move("key");
        return;
      }
      this.data = { ...identity, api_key: key, password: v.password };
    } else {
      this.apiKey = key;
      if (role === "data") this.data = { ...identity, api_key: key, password: v.password };
    }
    await this.continueRegistration();
  }

  async continueRegistration() {
    // A login before confirmation can issue another SMS and invalidate the first one.
    if (this.phonePending) {
      this.phonePending = false;
      return this.authenticate({ status: "needs_phone_verification" });
    }
    await this.authenticate(await this.client.login());
  }

  async authenticate(result) {
    if (this.closed) return;
    if (CHALLENGES.includes(result.status)) {
      Object.assign(this.state, {
        status: result.status,
        method: result.method || "",
        methods: result.methods || [],
      });
      this.move("challenge");
      return;
    }
    if (result.status === "verification_accepted") {
      this.move("challenge", _t("Code accepted. Continue to sign in and check the next step."));
      this.state.status = "resume";
      return;
    }
    if (
      result.status !== "authenticated" ||
      (this.client.session.apiKey && this.client.session.apiKey !== this.apiKey)
    ) {
      await this.release();
      this.state.register = false;
      this.data = null;
      this.move("login");
      this.state.error = _t("Sign-in failed. Check this account and use its existing API key.");
      if (this.state.role === "admin") this.apiKey = null;
      return;
    }
    if (this.state.role === "data") {
      await this.release();
      this.move("confirm");
      return;
    }
    this.move("admin");
  }
  get codeStep() {
    return ["needs_phone_verification", "needs_email_verification", "needs_mfa"].includes(this.state.status);
  }

  restartVerification() {
    return this.run(async () => {
      this.form.el.reset();
      this.state.message = "";
      await this.authenticate(await this.client.login());
    });
  }

  async verify(v) {
    const client = this.client;
    const status = this.state.status;
    // Keep the same SDK client for a rejected code. Repeating registration or
    // login would issue a new challenge. No code ever enters persistent state.
    const code = (v.code || "").replace(/\s/g, "");
    this.form.el.reset();
    if (this.codeStep && !/^[0-9]{6}$/.test(code)) {
      this.state.error = _t("Enter the six digits of the newest code.");
      return;
    }
    const actions = {
      needs_email_verification: () => client.verifyEmail(code),
      needs_phone_verification: () => client.verifyPhone(code),
      needs_mfa: () => client.submitMfaCode(code),
      needs_mfa_selection: () => client.selectMfaType(v.method),
      resume: () => client.login(),
    };
    let result;
    try {
      result = await actions[status]();
    } catch (error) {
      if (!this.codeStep) throw error;
      this.state.error =
        error?.status === 429
          ? _t("Too many attempts. Wait before trying again.")
          : _t(
              "Verification could not be confirmed. Enter the newest code again, or restart verification if it expired.",
            );
      return;
    }
    if (this.codeStep && result.status === "failed") {
      if (result.reason === "already_verified") {
        this.state.status = "resume";
        this.move("challenge", _t("Already verified. Continue to the next step."));
        return;
      }
      this.state.error =
        result.reason === "too_many_attempts"
          ? _t("Too many attempts. Wait before trying again.")
          : ["expired_code", "resend_required"].includes(result.reason)
            ? _t("This code expired. Use a newer code or restart verification.")
            : _t("Code not accepted. Enter the newest code and try again.");
      return;
    }
    await this.authenticate(result);
  }
  reviewEnrollment() {
    return this.run(async () => {
      if (this.provider) {
        const info = await this.client.getProviderConnection(this.state.bank);
        if (
          info.ResponseCode !== "00" ||
          typeof info.Enrolled !== "boolean" ||
          (info.Enrolled && !info.Version)
        )
          throw Error();
        this.state.existing = info.Enrolled;
        this.change = {
          expectedVersion: info.Enrolled ? info.Version : EMPTY_VERSION,
          idempotencyKey: crypto.randomUUID(),
        };
      }
      this.move("enroll");
    });
  }
  async enroll(v) {
    const bank = this.state.bank;
    this.form.el.reset();
    // One explicit mutation. Require fresh metadata after an uncertain result.
    this.move("admin");
    const response = this.provider
      ? await this.client.updateProviderConnection(bank, { ...v, Environment: "production" }, this.change)
      : await this.client.enrollCert({ Company: this.identity.company, WsUserId: v.ws, Code: v.code });
    if (response.ResponseCode !== "00") throw Error();
    this.state.message = _t("Enrollment accepted. Connect Data access to test it.");
  }
  useData(register) {
    return this.run(async () => {
      await this.release();
      this.state.role = "data";
      this.state.register = register;
      this.move("login");
    });
  }
  async save() {
    const j = this.journal;
    const payload = {
      company: this.options.company_id,
      bank: this.state.bank,
      journal: j.journal || j.id,
      iban: j.iban,
      start: this.state.start,
      practice: this.state.practice ? "42" : "",
      id: this.current?.id || 0,
      revision: this.current?.revision || "",
      data: this.data,
      consent: true,
    };
    const body = new FormData();
    body.set("csrf_token", odoo.csrf_token);
    body.set("payload", JSON.stringify(payload));
    const response = await fetch("/isecure/setup/connect", {
      method: "POST",
      body,
      credentials: "same-origin",
      redirect: "error",
      cache: "no-store",
    });
    if (!response.ok) throw Error();
    const result = await response.json();
    if (!result.id) {
      this.data = null;
      this.state.register = false;
      this.move("login");
      this.state.error = result.error || _t("Unable to activate.");
      return;
    }
    this.move("done");
    this.clean();
    return this.actions.doAction({
      type: "ir.actions.act_window",
      res_model: MODEL,
      res_id: result.id,
      views: [[false, "form"]],
      target: "current",
    });
  }
}
registry.category("actions").add("isecure.setup", Setup);
