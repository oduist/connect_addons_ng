/** @odoo-module **/

import session from "web.session";
import ajax from "web.ajax";

export const user = {
    userId: session.uid,
    context: session.user_context,
    hasGroup: name => session.user_has_group(name),
};

// Odoo 15 keeps two environments. owl.Component.env belongs to the legacy
// client and has none of the services below. notifications.js fills this in.
export const webClient = {services: {}};

export const router = {
    get current() {
        return webClient.services.router.current.hash;
    },
    replaceState(hash) {
        webClient.services.router.replaceState(hash);
    },
};

export function rpc(route, params = {}) {
    return ajax.jsonRpc(route, "call", params);
}
