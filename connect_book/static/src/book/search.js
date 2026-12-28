/** @odoo-module **/

// Use the same positions in the inert copy and in the rendered page.
export const TEXT_BLOCKS = "h1,h2,h3,h4,h5,h6,p,li,th,td,pre,.o_book_tab_label";
const NESTED_BLOCKS = ["OL", "UL", "P", "PRE", "DIV", "TABLE", "BLOCKQUOTE"];

function tidy(text) {
    return text.normalize("NFC").trim().replace(/\s+/gu, " ");
}

function readBlocks(html) {
    // Template contents are inert. In particular, indexing never loads images.
    const template = document.createElement("template");
    template.innerHTML = html;
    return Array.from(template.content.querySelectorAll(TEXT_BLOCKS), (node) => {
        let text = node.textContent;
        if (node.tagName === "LI") {
            // Nested blocks have their own results and destinations.
            // Inline markup joins without a space, so a phrase stays searchable.
            text = Array.from(node.childNodes, (child) =>
                NESTED_BLOCKS.includes(child.nodeName) ? " " : child.textContent
            ).join("");
        }
        return {text, heading: /^H[1-6]$/.test(node.tagName)};
    });
}

export function indexGuide(modules, read = readBlocks) {
    return modules.map(({id, title, pages}) => ({
        id, title,
        pages: pages.map((page) => {
            let section = -1;
            let label = page.title;
            const blocks = read(page.html).map(({text, heading}, position) => {
                text = tidy(text);
                if (heading) {
                    section = position;
                    label = text;
                }
                return {text, key: text.toLowerCase(), position, label, section};
            });
            return {id: page.id, title: page.title, blocks};
        }),
    }));
}

function sectionHits(blocks, query) {
    const hits = [];
    for (const block of blocks) {
        if (hits.at(-1)?.section === block.section) {
            continue;
        }
        const index = block.key.indexOf(query);
        if (index < 0) {
            continue;
        }
        const start = Math.max(0, index - 34);
        const end = index + query.length;
        hits.push({
            section: block.section,
            position: block.position,
            title: block.section === block.position ? "" : block.label,
            before: (start ? "…" : "") + block.text.slice(start, index),
            match: block.text.slice(index, end),
            after: block.text.slice(end, end + 54) + (block.text.length > end + 54 ? "…" : ""),
        });
    }
    return hits.sort((a, b) => hitRank(a) - hitRank(b));
}

function hitRank(hit) {
    if (hit.title) {
        return 3;
    }
    return hit.before || hit.after ? 2 : 1;
}

function pageRank(page) {
    return page.hits.length ? hitRank(page.hits[0]) : 0;
}

export function searchGuide(index, term) {
    const query = tidy(term).toLowerCase();
    const matches = [];
    for (const mod of index) {
        const moduleMatch = tidy(mod.title).toLowerCase().includes(query);
        const pages = [];
        for (const page of mod.pages) {
            const named = moduleMatch || tidy(page.title).toLowerCase().includes(query);
            const hits = !named && query.length >= 2 ? sectionHits(page.blocks, query) : [];
            if (named || hits.length) {
                pages.push({id: page.id, title: page.title, hits});
            }
        }
        if (pages.length) {
            pages.sort((a, b) => pageRank(a) - pageRank(b));
            matches.push({id: mod.id, title: mod.title, pages});
        }
    }
    return matches.sort((a, b) => pageRank(a.pages[0]) - pageRank(b.pages[0]));
}
