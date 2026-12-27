/** @odoo-module **/

import session from "web.session";
import ajax from "web.ajax";

export const user = {
    userId: session.uid,
    context: session.user_context,
    hasGroup: name => session.user_has_group(name),
};

export const router = {
    get current() {
        return owl.Component.env.services.router.current.hash;
    },
    replaceState(hash) {
        owl.Component.env.services.router.replaceState(hash);
    },
};

export function rpc(route, params = {}) {
    return ajax.jsonRpc(route, "call", params);
}
