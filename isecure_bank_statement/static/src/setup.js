/** @odoo-module **/
// SPDX-License-Identifier: AGPL-3.0-or-later
import { Component, onWillStart, onWillUnmount, useEffect, useRef, useState } from "@odoo/owl";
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

// SDK failures can be HTTP errors or a failed response in an HTTP 200.
// Show only our own instructions, never free-form service text or credentials.
function refusal(error) {
  if (error?.name === "ISecureHttpError" && error.status === 400 && error.responseCode === "01")
    return error.responseText;
  if (error?.ResponseCode === "01") return error.ResponseText;
}

function registrationError(error, simulator, admin) {
  const reason = refusal(error);
  if (error?.status === 429) return _t("Too many registration attempts. Wait before trying again.");
  if (error?.name === "ISecurePasswordValidationError" ||
      reason === "Password must contain at least 20 characters, including uppercase and lowercase letters, a number and a special character.")
    return _t("Use at least 20 characters, including A–Z, a–z, a digit and a symbol such as ! or #.");
  switch (reason) {
    case "Company API Key already exists, use that one":
      if (admin) return simulator
        ? _t("This company name is already reserved in Bank Simulator. Choose Suggest a test name and enter your password again. If you already have an account, choose Sign in as Admin.")
        : _t("This company name is already registered or reserved. Sign in as Admin with the existing key or ask ISECure to check the registration.");
      break;
    case "Signup failed, admin user already registered":
      return _t("This Admin account already exists. Choose Sign in as Admin with its original email and API key.");
    case "Signup failed, data user already registered":
      return _t("This Data account already exists. Choose Connect existing Data account to finish verification or review access.");
    case "Signup failed, must verify email and phone, before registering additional user":
      return _t("Finish phone and email verification for the first account before adding another account.");
    case "Signup failed, API Key does not match":
    case "API Key not recognized":
    case "Invalid parameter(s): ApiKey":
      return _t("The API key does not match. Choose Start over and sign in with the key for this company and environment.");
    case "Signup failed, company does not match":
      return _t("Enter the exact company name used for the original registration.");
    case "Signup failed, phone does not match":
      return _t("Enter the phone number used for the original registration, including the country code.");
    case "Signup failed, name does not match":
      return _t("Enter the contact name used for the original registration.");
    case "Invalid parameter(s): Phone":
      return _t("Check the phone number. For a Finnish number, use +358 and omit the first 0.");
    case "Invalid parameter(s): Email":
    case "Invalid parameter(s): email":
      return _t("Check the email address, including the part after @.");
    case "Invalid parameter(s): Company":
    case "Invalid parameter(s): Name":
      return _t("Check the company and contact names. Both are required.");
    case "Signup failed":
      return _t("The identity service rejected registration. Check the phone number and email. If you already registered, sign in with the original key.");
    case "Challenge verification failed.":
      return _t("The registration security check failed. Enter your password again to start a new check.");
  }
  return _t("Registration could not be confirmed. Check for a verification message or ask ISECure to check your account before registering again.");
}

export class Setup extends Component {
  static template = "isecure_bank_statement.Setup";
  static props = ["*"];

  setup() {
    this.orm = useService("orm");
    this.actions = useService("action");
    this.form = useRef("form");
    this.state = useState({
      step: "choose",
      statementType: "",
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
      finish: false,
      live: false,
    });
    useEffect(
      () => {
        if (this.state.error) this.form.el?.querySelector('[role="alert"]')?.scrollIntoView({ block: "nearest" });
      },
      () => [this.state.error, this.state.busy],
    );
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
    this.state.statementType = "";
    this.state.journal = "";
    this.state.start = this.current?.start || this.options.today;
    this.state.practice = false;
  }
  chooseChannel(ev) {
    this.state.bank = ev.target.value;
    this.state.statementType = "";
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
      statementType: "",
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
    this.state.finish = false;
    this.state.register = mode === "register";
    this.move("login");
  }

  suggestCompany() {
    const field = this.form.el.elements.company;
    field.value = "Odoo Test " + crypto.randomUUID().slice(0, 8);
    this.identity = { ...this.identity, company: field.value };
    field.focus();
    this.state.error = "";
  }
  existingAccount() {
    this.apiKey = null;
    this.state.finish = this.state.role === "data";
    this.state.register = false;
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
      phone: register ? v.phone.replace(/\s/g, "") : v.phone.trim(),
      email: v.email.trim(),
    };
    // Owl reapplies bound values on error. Keep edits, never passwords or codes.
    this.identity = identity;
    if (!key || Object.values(identity).some((x) => !x)) {
      this.state.error = _t("Complete all account fields.");
      return;
    }
    if (register && (!/^\+[1-9][0-9]{6,14}$/.test(identity.phone) || identity.phone.startsWith("+3580"))) {
      this.state.error = _t("Enter + and the country code, then digits only. For a Finnish number, use +358 and omit the first 0.");
      return;
    }
    if (register && v.password.length < 20) {
      this.state.error = _t("Password too short. Use at least 20 characters.");
      return;
    }
    if (register && v.password !== v.repeat) {
      this.state.error = _t("The passwords do not match. Enter the same password twice.");
      return;
    }
    this.form.el.elements.password.value = "";
    if (this.form.el.elements.key) this.form.el.elements.key.value = "";
    if (this.form.el.elements.repeat) this.form.el.elements.repeat.value = "";
    if (role === "data" && !register && !v.finish) {
      this.data = { ...identity, api_key: key, password: v.password };
      this.move("confirm");
      return;
    }
    try {
      await loadJS("/isecure_bank_statement/static/lib/setup-sdk.js?v=6.1.0-2");
    } catch {
      this.state.error = _t("The ISECure sign-in tools could not load. Reload Odoo and try again. No details were sent.");
      return;
    }
    if (this.closed) return;
    const { WSChannel, AxiosTransport } = window.ISECureSetupSDK || {};
    if (!WSChannel || !AxiosTransport) {
      this.state.error = _t("Reload Odoo to update the ISECure sign-in tools. No details were sent.");
      return;
    }
    // The SDK retries 429 even for writes. Only the user should request another code or submission.
    const transport = new AxiosTransport({ retries: 0 });
    const client = new WSChannel({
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
    }, { transport });
    this.client = client;
    if (register) {
      let result;
      try {
        result = await client.register();
      } catch (error) {
        if (!this.closed) this.state.error = registrationError(error, bank === "simulator", role === "admin");
        this.client = null;
        return;
      }
      if (this.closed) return;
      if (
        result?.ResponseCode !== "00" ||
        typeof result.ApiKey !== "string" ||
        !result.ApiKey.trim() ||
        result.ApiKey === "0" ||
        (key !== "0" && result.ApiKey !== key)
      ) {
        this.client = null;
        this.state.error = registrationError(result, bank === "simulator", role === "admin");
        return;
      }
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
    await this.signIn();
  }

  async signIn() {
    let result;
    try {
      result = await this.client.login();
    } catch (error) {
      if (!this.closed) await this.signInFailed(error);
      return;
    }
    await this.authenticate(result);
  }

  async signInFailed(error) {
    const data = this.state.role === "data";
    const registered = this.state.register;
    await this.release();
    if (this.closed) return;
    this.data = null;
    this.apiKey = null;
    this.state.finish = data;
    this.state.register = false;
    this.move("login", registered
      ? _t("Registration succeeded. Sign in with the saved API key to finish verification. Do not register again.")
      : "");
    if (error?.status === 429 || error?.reason === "too_many_attempts") {
      this.state.error = _t("Too many sign-in attempts. Wait before signing in again.");
    } else if (error?.status >= 500 || error instanceof TypeError) {
      this.state.error = _t("Could not reach the sign-in service. Check your connection and sign in again later.");
    } else {
      this.state.error = this.state.bank === "simulator"
        ? _t("Sign-in failed. Check the account type, email, password and API key for Bank Simulator. Live credentials belong to a separate environment.")
        : _t("Sign-in failed. Check the account type, email, password and live ISECure API key. Simulator credentials belong to a separate environment.");
    }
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
      return this.signInFailed(result);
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
      await this.signIn();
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
    if (status === "resume") return this.signIn();
    const actions = {
      needs_email_verification: () => client.verifyEmail(code),
      needs_phone_verification: () => client.verifyPhone(code),
      needs_mfa: () => client.submitMfaCode(code),
      needs_mfa_selection: () => client.selectMfaType(v.method),
    };
    let result;
    try {
      result = await actions[status]();
    } catch (error) {
      if (this.closed) return;
      if (!this.codeStep) return this.signInFailed(error);
      this.state.error =
        error?.status === 429
          ? _t("Too many attempts. Wait before trying again.")
          : _t(
              "Verification could not be confirmed. Enter the newest code again, or restart verification if it expired.",
            );
      return;
    }
    if (this.closed) return;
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
    if (this.channel.enroll === false) return;
    return this.run(async () => {
      if (this.provider) {
        let info;
        try {
          info = await this.client.getProviderConnection(this.state.bank);
        } catch {
          this.state.error = _t("Could not read the provider settings. Check your Admin access and subscription.");
          return;
        }
        if (
          info.ResponseCode !== "00" ||
          typeof info.Enrolled !== "boolean" ||
          info.Environment !== "production" ||
          !/^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(info.Version) ||
          (info.Enrolled && info.Version === EMPTY_VERSION)
        ) {
          this.state.error = _t("Could not confirm the production provider settings. No credentials were changed.");
          return;
        }
        this.state.existing = info.Enrolled;
        this.change = {
          expectedVersion: info.Version,
          idempotencyKey: crypto.randomUUID(),
        };
      }
      this.move("enroll");
    });
  }
  async enroll(v) {
    if (this.channel.enroll === false) return;
    const bank = this.state.bank;
    this.form.el.reset();
    // One explicit mutation. Require fresh metadata after an uncertain result.
    this.move("admin");
    const change = this.change;
    this.change = null;
    try {
      if (this.provider) {
        const response = await this.client.updateProviderConnection(bank, { ...v, Environment: "production" }, change);
        if (response.ResponseCode !== "00" || response.Enrolled !== true ||
            response.Environment !== "production" || response.Version !== change.idempotencyKey) throw Error();
      } else {
        const response = await this.client.enrollCert({ Company: this.identity.company, WsUserId: v.ws, Code: v.code });
        if (response.ResponseCode !== "00") throw Error();
      }
    } catch (error) {
      this.state.error = [409, 412].includes(error?.status)
        ? _t("The provider settings changed in another session. Choose Set up service to review the latest version.")
        : _t("Enrollment could not be confirmed. Check the service in ISECure before trying again. Do not reuse a bank activation code.");
      return;
    }
    this.state.message = _t("Enrollment accepted. Connect Data access to test it.");
  }
  useData(register) {
    return this.run(async () => {
      await this.release();
      this.state.finish = false;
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
    if (!this.current && this.channel.statements?.length) {
      payload.statement_type = this.state.statementType || this.channel.statements[0];
    }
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
