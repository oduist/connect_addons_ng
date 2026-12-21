/** @odoo-module **/

import { registry } from "@web/core/registry";
import { rpc } from "@web/core/network/rpc";
import { Component, useState, useRef, onWillStart, onPatched, markup } from "@odoo/owl";
import { indexGuide, searchGuide, TEXT_BLOCKS } from "./search";

/**
 * The "Book" client action: a two-pane documentation viewer.
 * On the left -- a searchable list of the installed Connect modules, each with
 * its own pages; on the right -- the page you selected.
 */
export class BookApp extends Component {
    static template = "connect_book.BookApp";
    static props = { "*": true };
    //: JSON endpoint the book pulls its pages from. Subclasses override it
    //  (e.g. the Admin Guide reads /connect_book/admin) -- everything else is shared.
    static endpoint = "/connect_book/book";

    setup() {
        this.state = useState({
            modules: [],
            activeId: null,
            search: "",
            browsing: false,
            loaded: false,
        });
        this.contentRef = useRef("content");

        onPatched(() => this.scrollToHeading());
        onWillStart(async () => {
            const data = await rpc(this.constructor.endpoint);
            this.state.modules = data.modules || [];
            this.state.loaded = true;
            const first = this.state.modules[0];
            if (first && first.pages.length) {
                this.state.activeId = first.pages[0].id;
            }
        });
    }

    get filteredModules() {
        const query = this.state.search.trim();
        if (!query) {
            return this.state.modules;
        }
        // This cache belongs only to the current guide and component lifetime.
        if (query !== this.lastQuery) {
            this.index ??= indexGuide(this.state.modules);
            this.lastMatches = searchGuide(this.index, query);
            this.lastQuery = query;
        }
        return this.lastMatches;
    }

    get activePage() {
        // Keep the markup object stable while the user changes the search or
        // opens the mobile contents list. A replacement discards the highlight.
        if (this.renderedPage?.id === this.state.activeId) {
            return this.renderedPage;
        }
        for (const mod of this.state.modules) {
            const page = mod.pages.find((p) => p.id === this.state.activeId);
            if (page) {
                this.renderedPage = { ...page, body: markup(page.html) };
                return this.renderedPage;
            }
        }
        return null;
    }

    selectMatch(page) {
        this.selectPage(page.id, page.hits?.[0]?.position);
    }

    toggleContents() {
        this.state.browsing = !this.state.browsing;
    }

    /**
     * Open a page by id, ignoring an id this book does not hold.
     *
     * A cross-reference can point at a page that is not in this book -- an
     * administrator page reached from the User Guide, or a page belonging to a
     * module that is not installed here. Blanking the content pane would be a
     * worse answer than staying put, so an unknown id is a no-op.
     */
    selectPage(id, position = null) {
        const known = this.state.modules.some((mod) =>
            mod.pages.some((page) => page.id === id)
        );
        if (!known) {
            return;
        }
        const needsPatch = this.state.activeId !== id || this.state.browsing;
        this.clearHit();
        this.position = position;
        this.state.browsing = false;
        this.state.activeId = id;
        // A new page starts at its own beginning: carrying the previous page's
        // scroll position over drops the reader into the middle of the text.
        if (this.contentRef.el) {
            this.contentRef.el.scrollTop = 0;
        }
        if (!needsPatch) {
            this.scrollToHeading();
        }
    }

    clearHit() {
        this.contentRef.el?.querySelector(".o_connect_book_hit")?.classList.remove("o_connect_book_hit");
    }

    scrollToHeading() {
        if (Number.isInteger(this.position) && this.contentRef.el) {
            const block = this.contentRef.el.querySelectorAll(TEXT_BLOCKS)[this.position];
            block?.classList.add("o_connect_book_hit");
            block?.scrollIntoView({block: block.matches("h1,h2,h3,h4,h5,h6") ? "start" : "center"});
            this.position = null;
        }
        if (this.heading && this.contentRef.el) {
            const target = this.contentRef.el.querySelector("#" + CSS.escape(this.heading));
            target?.scrollIntoView({ block: "start" });
            this.heading = null;
        }
    }

    onSearch(ev) {
        this.clearHit();
        this.state.search = ev.target.value;
        this.state.browsing = true;
    }

    onSearchKey(ev) {
        if (ev.isComposing) {
            return;
        }
        if (ev.key === "Escape") {
            this.clearHit();
            this.state.search = "";
            this.state.browsing = false;
        } else if (ev.key === "Enter" && this.state.search.trim()) {
            const page = this.filteredModules[0]?.pages[0];
            if (page) {
                this.selectMatch(page);
            }
        } else {
            return;
        }
        ev.preventDefault();
    }

    /**
     * Follow a cross-reference between two documentation pages.
     *
     * The Markdown cross-links pages by file name; the server rewrites those
     * into `data-book-page="<module>/<path>"` (see
     * `connect.book._rewrite_internal_links`) because a bare `.md` href means
     * nothing inside Odoo. Anything else in the page -- external links
     * included -- is left to the browser.
     */
    onContentClick(ev) {
        const anchor = ev.target.closest("[data-book-page]");
        if (!anchor) {
            return;
        }
        ev.preventDefault();
        const current = this.state.activeId;
        this.selectPage(anchor.dataset.bookPage);
        if (this.state.activeId === anchor.dataset.bookPage) {
            this.heading = anchor.getAttribute("href").slice(1);
            if (current === this.state.activeId) {
                this.scrollToHeading();
            }
        }
    }
}

registry.category("actions").add("connect_book.book", BookApp);
