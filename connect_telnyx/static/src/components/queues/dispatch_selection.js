/** @odoo-module **/

export function availableAgent(row, value) {
    return row.agents.find(agent => String(agent.id) === value)?.id
}

export function keepSelections(previous, current, choices) {
    const selected = {}
    for (const row of current) {
        const before = previous.find(r => r.id === row.id)
        const id = choices[row.id]
        if (before?.index === row.index && row.agents.some(a => a.id === id)) {
            selected[row.id] = id
        }
    }
    return selected
}
