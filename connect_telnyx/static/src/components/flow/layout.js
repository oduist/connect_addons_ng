/** @odoo-module **/

export const WIDTH = 190
export const HEAD = 62
export const ROW = 27

export function ports(node, publishedView = false) {
    if (publishedView) return Object.keys(node.exits)
    switch (node.type) {
        case "start":
        case "sound":
            return ["next"]
        case "schedule":
            return ["open", "closed"]
        case "menu":
            return [...(node.choices || []).map(c => "key:" + c.key), "invalid", "silence"]
        case "ai_gather":
            return [...(node.match ? ["matched"] : []), "collected", "incomplete"]
        case "queue":
            return ["timeout", "overflow"]
        default:
            return []
    }
}

export function newNode(type, id) {
    const node = { id, type, exits: {} }
    if (type === "menu") {
        Object.assign(node, {
            choices: [{key: "1", speech: ""}], input: "dtmf", timeout: 5, attempts: 1, digits: 1, prompt: "",
        })
    } else if (type === "ai_gather") {
        Object.assign(node, {
            prompt: "", answers: [{name: "reason", type: "string", description: ""}],
            match: "", equals: "", retain: false,
        })
    } else if (type === "schedule") {
        Object.assign(node, {month_from: 1, month_to: 12, day_from: 1, day_to: 31})
    }
    return node
}

export function removeNode(graph, id) {
    if (id === "start") return graph
    return graph.filter(n => n.id !== id).map(node => ({
        ...node, exits: Object.fromEntries(Object.entries(node.exits).filter(([, to]) => to !== id)),
    }))
}

// Topological ranks keep converging paths in one column. Invalid drafts
// can have cycles and disconnected nodes, so always place leftovers.
export function arrange(graph) {
    const byId = new Map(graph.map(n => [n.id, n]))
    const counts = new Map(graph.map(n => [n.id, 0]))
    const ranks = new Map(graph.map(n => [n.id, n.type === "start" ? 0 : 1]))
    for (const n of graph) {
        for (const id of Object.values(n.exits)) {
            if (counts.has(id)) counts.set(id, counts.get(id) + 1)
        }
    }
    const queue = graph.filter(n => counts.get(n.id) === 0)
    while (queue.length) {
        const node = queue.shift()
        for (const id of Object.values(node.exits)) {
            if (!counts.has(id)) continue
            ranks.set(id, Math.max(ranks.get(id), ranks.get(node.id) + 1))
            counts.set(id, counts.get(id) - 1)
            if (counts.get(id) === 0) queue.push(byId.get(id))
        }
    }
    const y = new Map(), layout = {}
    const columns = 1 + Math.floor((11800 - 50) / (WIDTH + 78))
    // Wrap long paths into the next free row of an existing column.
    for (const n of [...graph].sort((a, b) => ranks.get(a.id) - ranks.get(b.id))) {
        let column = ranks.get(n.id) % columns
        const rows = Math.max(ports(n).length, Object.keys(n.exits).length)
        const height = HEAD + ROW * rows
        for (let i = 0; i < columns && (y.get(column) || 66) > Math.min(11800, 12000 - height); i++) {
            column = (column + 1) % columns
        }
        const top = y.get(column) || 66
        layout[n.id] = [50 + column * (WIDTH + 78), top]
        y.set(column, top + height + 52)
    }
    return layout
}

export function connector(from, to, row, viaY = 0) {
    const x = from[0] + WIDTH
    const y = from[1] + HEAD + ROW * (row + 0.5)
    const end = to[0] - 6, top = to[1] + HEAD / 2
    const bend = Math.max(40, Math.round((end - x) * 0.5))
    if (viaY && end - x > WIDTH) {
        const distance = 24 + Math.min(row, 4) * 4
        return `M${x},${y} C${x+distance},${y} ${x+distance},${viaY} ${x+distance*2},${viaY} H${end-distance*2} C${end-distance},${viaY} ${end-distance},${top} ${end},${top}`
    }
    if (end - x >= 30) return `M${x},${y} C${x+bend},${y} ${end-bend},${top} ${end},${top}`
    const via = Math.max(9, Math.min(from[1], to[1]) - 24 - row * 4)
    return `M${x},${y} C${x+48},${y} ${x+48},${via} ${x},${via} H${end} C${end-40},${via} ${end-40},${top} ${end},${top}`
}
