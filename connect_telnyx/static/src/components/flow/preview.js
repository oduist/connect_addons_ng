/** @odoo-module **/

export function sampleKey(node, field) {
    return JSON.stringify([node.id, field.name, field.type])
}

function typedSample(node, samples) {
    const data = Object.create(null)
    for (const field of node.answers || []) {
        const value = samples[sampleKey(node, field)]
        if (typeof value !== "string" || !value.trim()) continue
        if (field.type === "integer" && /^-?[0-9]+$/.test(value.trim()) && Number.isSafeInteger(Number(value))) {
            data[field.name] = Number(value)
        } else if (field.type === "boolean" && (value === "true" || value === "false")) {
            data[field.name] = value === "true"
        } else {
            // Text references keep leading zeros. Invalid integer samples
            // stay strings so the server takes the same incomplete branch.
            data[field.name] = value
        }
    }
    return JSON.stringify(data)
}

export function previewInputs({graph, inputs, samples, raw}) {
    return Object.fromEntries(graph.filter(node => ["ai_gather", "menu", "queue"].includes(node.type))
        .map(node => {
            if (node.type === "ai_gather" && !raw[node.id]) return [node.id, typedSample(node, samples)]
            return [node.id, inputs[node.id] || (node.type === "queue" ? "timeout" : "")]
        }))
}
