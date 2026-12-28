/** @odoo-module **/

import { ConnectBrand } from "@connect/components/brand/brand";
import { registry } from "@web/core/registry";
import { rpc } from "@connect/utils/client";
import { user } from "@connect/utils/client";
import { session } from "@web/session";
import { browser } from "@web/core/browser/browser";
import { router, webClient } from "@connect/utils/client";
const { Component } = owl;
const { useState } = owl.hooks;
const { useRef } = owl.hooks;
const { onMounted } = owl.hooks;
const { onWillStart } = owl.hooks;
import { useEffect } from "@web/core/utils/hooks";
import { indexGuide, searchGuide, TEXT_BLOCKS } from "./search";
import { currentPage, installedElements } from "./catalog";
import { Alchemy } from "./alchemy";
import { combineGuides, outline } from "./navigation";

export class BookApp extends Component {
    static template = "connect_book.BookApp";
    static components = { Alchemy, ConnectBrand };

    setup() {
        // OWL 1 has no .bind suffix for props.
        this.openGuide = this.openGuide.bind(this);
        this.showCatalog = this.showCatalog.bind(this);
        this.state = useState({
            activeId: null, search: "", browsing: false, section: "",
        });
        this.contentRef = useRef("content");
        this.storageKey = `connect.book.${session.db}.${user.userId}`;
        onWillStart(async () => {
            const [book, admin] = await Promise.all([
                rpc("/connect_book/book"),
                user.hasGroup("connect.group_admin").then(allowed =>
                    allowed ? rpc("/connect_book/admin") : {modules: []}
                ),
            ]);
            this.modules = combineGuides(book.modules, admin.modules);
            this.pages = new Map();
            for (const mod of this.modules) {
                for (const page of mod.pages) {
                    this.pages.set(page.id, {...page, module: mod});
                }
            }
            this.catalog = installedElements(this.modules);
            this.saved = this.pages.get(currentPage(browser.localStorage.getItem(this.storageKey)));
            const initialPage = currentPage(router.current.book_page);
            if (this.pages.has(initialPage)) {
                this.state.activeId = initialPage;
                this.heading = router.current.book_section;
            }
        });
        onMounted(() => {
            // The action service resets the URL right after mounting. Keep the
            // open page in that update, so reload and browser history work.
            // Only pushState joins it: a pending replaceState is discarded.
            if (this.state.activeId) {
                webClient.services.router.pushState({
                    book_page: this.state.activeId, book_section: router.current.book_section,
                });
            }
        });
        useEffect(() => this.moveToTarget(), () => [this.state.activeId]);
    }

    get activePage() {
        const page = this.pages.get(this.state.activeId);
        if (!page) {
            return null;
        }
        if (this.renderedPage?.id !== page.id) {
            const template = document.createElement("template");
            template.innerHTML = page.html;
            const headings = outline(template.content.querySelectorAll("h2,h3,h4"));
            this.renderedPage = {...page, headings, body: template.innerHTML};
        }
        return this.renderedPage;
    }

    get groups() {
        const query = this.state.search.trim();
        if (query) {
            if (query !== this.lastQuery) {
                this.index ??= indexGuide(this.modules);
                this.lastMatches = searchGuide(this.index, query);
                this.lastQuery = query;
            }
            return this.lastMatches;
        }
        const pages = this.activePage?.module.pages || [];
        return ["user", "admin"].map(id => ({
            id, pages: pages.filter(page => page.guide === id),
        })).filter(group => group.pages.length);
    }

    showCatalog() {
        this.saved = this.activePage;
        this.state.activeId = null;
        this.state.search = "";
        this.state.browsing = false;
        router.replaceState({book_page: undefined, book_section: undefined});
    }

    openGuide(id) {
        this.state.search = "";
        this.selectPage(id);
    }

    changeModule(ev) {
        const mod = this.modules.find(mod => mod.id === ev.target.value);
        const page = mod.pages.find(page => page.guide === this.activePage.guide);
        this.state.search = "";
        this.selectPage((page || mod.pages[0]).id);
        this.state.browsing = true;
    }

    selectPage(id, position = null, heading = "") {
        if (!this.pages.has(id)) {
            return;
        }
        const same = id === this.state.activeId;
        this.clearHit();
        this.position = position;
        this.heading = heading;
        this.state.browsing = false;
        this.state.activeId = id;
        browser.localStorage.setItem(this.storageKey, id);
        router.replaceState({book_page: id, book_section: heading || undefined});
        if (same) {
            this.moveToTarget();
        }
    }

    moveToTarget() {
        const el = this.contentRef.el;
        if (!el) {
            this.headings = [];
            return;
        }
        el.scrollTop = 0;
        this.headings = [...el.querySelectorAll("h2,h3,h4")];
        let target;
        let block = "start";
        if (Number.isInteger(this.position)) {
            target = el.querySelectorAll(TEXT_BLOCKS)[this.position];
            target?.classList.add("o_connect_book_hit");
            block = "center";
        } else if (this.heading) {
            // The page title can share its ID with a heading in the outline.
            const id = String(this.heading);
            target = this.headings.find(node => node.id === id) ||
                el.querySelector("#" + CSS.escape(id));
        }
        this.target = target;
        if (target) {
            target.scrollIntoView({block});
            // Embedded images get their height only once loaded, which moves the
            // target away in browsers that do not adjust the scroll position.
            const images = [...el.querySelectorAll("img[src^='data:']")].filter(image => !image.complete);
            if (images.length) {
                Promise.all(images.map(image => new Promise(resolve => {
                    image.addEventListener("load", resolve);
                    image.addEventListener("error", resolve);
                }))).then(() => {
                    if (this.target === target) {
                        target.scrollIntoView({block});
                    }
                });
            }
        }
        this.heading = "";
        this.position = null;
        this.onScroll();
    }

    onScroll() {
        const el = this.contentRef.el;
        if (!el) {
            // A queued scroll event can arrive after returning to the catalog.
            return;
        }
        const top = el.getBoundingClientRect().top + 64;
        let active = this.headings?.[0];
        for (const heading of this.headings || []) {
            if (heading.getBoundingClientRect().top > top) {
                break;
            }
            active = heading;
        }
        if (el.scrollTop && el.scrollTop + el.clientHeight >= el.scrollHeight - 1) {
            active = this.headings.at(-1);
        }
        this.state.section = active?.id || "";
    }

    clearHit() {
        this.contentRef.el?.querySelector(".o_connect_book_hit")?.classList.remove("o_connect_book_hit");
    }

    onSearch(ev) {
        this.clearHit();
        this.state.search = ev.target.value;
        this.state.browsing = true;
    }

    onSearchKey(ev) {
        if (ev.isComposing) {
            // This key belongs to the input method, for example for Japanese.
            return;
        }
        if (ev.key === "Escape") {
            this.state.search = "";
            this.state.browsing = false;
        } else if (ev.key === "Enter" && this.state.search.trim()) {
            const page = this.groups[0]?.pages[0];
            if (page) {
                this.selectPage(page.id, page.hits?.[0]?.position);
            }
        } else {
            return;
        }
        ev.preventDefault();
    }

    onOutlineChange(ev) {
        this.selectPage(this.state.activeId, null, ev.target.value);
        ev.target.value = "";
    }

    onContentClick(ev) {
        const anchor = ev.target.closest("a[href^='#']");
        if (!anchor) {
            return;
        }
        // A link the Book cannot follow must leave the URL and history alone.
        ev.preventDefault();
        if (anchor.dataset.bookPage) {
            this.selectPage(anchor.dataset.bookPage, null, anchor.getAttribute("href").slice(1));
        }
    }
}

registry.category("actions").add("connect_book.book", BookApp);
// Keep old action bookmarks functional after the menu upgrade.
registry.category("actions").add("connect_book.admin", BookApp);
