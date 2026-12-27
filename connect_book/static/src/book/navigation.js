/** @odoo-module **/

// Keep guide boundaries visible while using the original page IDs for links.
export function combineGuides(userModules, adminModules) {
    const byId = new Map();
    for (const [guide, modules] of [["user", userModules], ["admin", adminModules]]) {
        for (const {id, title, pages, stats, requires} of modules) {
            if (!pages.length) {
                continue;
            }
            if (!byId.has(id)) {
                byId.set(id, {id, title, stats, requires, pages: []});
            }
            byId.get(id).pages.push(...pages.map(page => ({...page, guide})));
        }
    }
    return [...byId.values()].sort((a, b) =>
        Number(b.id === "connect") - Number(a.id === "connect") ||
        a.title.localeCompare(b.title)
    );
}

export function outline(headings) {
    const used = new Set();
    return Array.from(headings, (node) => {
        const base = node.id || "section";
        let id = base;
        let n = 1;
        while (used.has(id)) {
            id = base + "-" + n++;
        }
        used.add(id);
        node.id = id;
        return {id, title: node.textContent, level: Number(node.tagName.slice(1))};
    });
}
