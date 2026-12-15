/** @odoo-module **/
// SPDX-License-Identifier: AGPL-3.0-or-later
import { Component, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { _t } from "@web/core/l10n/translation";

class Merchant extends Component {
    static template = "isecure_mobilepay.Merchant";
    static props = ["*"];
    setup() {
        this.info = this.props.action.params;
        this.state = useState({busy: false, error: false, remove: false});
        this.actions = useService("action");
        this.notify = useService("notification");
    }
    close() {
        return this.actions.doAction({type: "ir.actions.act_window_close"});
    }
    async save(ev) {
        if (this.state.busy) return;
        const form = ev.currentTarget;
        const body = new FormData(form);
        form.reset();
        this.state.busy = true;
        this.state.error = false;
        try {
            if (location.protocol !== "https:") throw Error();
            body.set("csrf_token", odoo.csrf_token);
            body.set("id", this.info.id);
            body.set("revision", this.info.revision);
            body.set("remove", this.state.remove ? "yes" : "no");
            const response = await fetch("/isecure/mobilepay/merchant", {
                method: "POST", body, credentials: "same-origin", redirect: "error", cache: "no-store",
            });
            if (!response.ok || !(await response.json()).saved) throw Error();
            this.notify.add(this.state.remove ? _t("Merchant access removed.") : _t("Access verified and saved. No payment was created."), {type: "success"});
            await this.close();
        } catch {
            this.state.error = true;
        } finally {
            this.state.busy = false;
        }
    }
}
registry.category("actions").add("isecure.merchant", Merchant);
