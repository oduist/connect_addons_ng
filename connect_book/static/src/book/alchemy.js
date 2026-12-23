/** @odoo-module **/

import { ConnectBrand } from "@connect/components/brand/brand";
import { Component, proxy, signal, t, useLayoutEffect, useProps } from "@odoo/owl";
import { browser } from "@web/core/browser/browser";
import { _t } from "@web/core/l10n/translation";

export class Alchemy extends Component {
    static components = { ConnectBrand };
    static template = "connect_book.Alchemy";
    props = useProps({modules: t.array(), openGuide: t.function(), saved: t.any().optional(), searching: t.boolean(), slots: t.object()});

    setup() {
        this.elements = this.props.modules;
        this.integrationCount = this.elements.reduce((n, m) => n + m.integrations.length, 0);
        const saved = this.props.saved?.module.id;
        this.icons = {core: "deployed_code", providers: "signal_cellular_alt", agents: "auto_awesome", apps: "apps", memory: "database"};
        const labels = {
            core: _t("Core"), providers: _t("Providers"), agents: _t("AI agents"),
            apps: _t("Odoo apps"), memory: _t("Memory"),
        };
        this.families = Object.entries(labels).map(([id, label]) => ({
            id, label, count: this.elements.filter(m => m.family === id).length,
        })).filter(family => family.count);
        this.labels = labels;
        this.grid = signal.ref();
        this.dialog = signal.ref();
        this.state = proxy({
            category: "", paused: false, light: browser.localStorage.getItem("connect.book.light") === "1",
            current: this.elements.find(m => m.id === saved || m.integrations.some(i => i.id === saved))?.id || this.elements.find(m => m.id === "connect_telnyx")?.id,
        });
        useLayoutEffect(() => {
            if (!this.grid() || this.state.paused || this.props.searching ||
                window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
                return;
            }
            const grid = this.grid();
            let active;
            let cursor = 0;
            const advance = () => {
                active?.removeAttribute("data-shine");
                const cells = [...grid.children].filter(cell => {
                    const {top, bottom, height} = cell.getBoundingClientRect();
                    return height && top >= 0 && bottom <= window.innerHeight;
                });
                if (cells.length && !document.hidden) {
                    active = cells[cursor++ % cells.length];
                    active.setAttribute("data-shine", "");
                }
            };
            advance();
            const timer = browser.setInterval(advance, 2400);
            return () => {
                browser.clearInterval(timer);
                active?.removeAttribute("data-shine");
            };
        }, () => [this.state.category, this.state.paused, this.props.searching]);
    }

    get visible() {
        return this.elements.filter(m => !this.state.category || m.family === this.state.category);
    }

    get selected() {
        return this.visible.find(m => m.id === this.state.current) || this.visible[0];
    }

    filter(id) {
        this.state.category = this.state.category === id ? "" : id;
        this.state.current = this.visible[0].id;
    }

    cycle(delta) {
        const items = this.visible;
        this.state.current = items[(items.indexOf(this.selected) + delta + items.length) % items.length].id;
    }

    theme() {
        this.state.light = !this.state.light;
        browser.localStorage.setItem("connect.book.light", this.state.light ? "1" : "0");
    }

    preview(mod) {
        this.state.current = mod.id;
        this.dialog().showModal();
    }
}
