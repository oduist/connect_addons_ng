/** @odoo-module **/

export function duration(seconds) {
    if (seconds === null || seconds === undefined) return "—"
    const whole = Math.max(0, Math.round(seconds))
    const two = n => String(n).padStart(2, "0")
    const hours = Math.floor(whole / 3600)
    return (hours ? hours + ":" : "") + two(Math.floor(whole / 60) % 60) + ":" + two(whole % 60)
}

export function change(current, previous) {
    if (!previous) return current ? null : 0
    return Math.round((current - previous) / previous * 1000) / 10
}

export function trend(current, previous, metric) {
    const n = current.length
    const peak = Math.max(1, ...current.map(d => d[metric]), ...previous.map(d => d[metric]))
    const step = Math.max(1, Math.ceil(peak / 4))
    const top = step * 4
    function points(items) {
        return items.map((item, index) => {
            const x = n > 1 ? 840 * index / (n - 1) : 420
            const y = 160 - item[metric] * 160 / top
            return {x, y, item, index}
        })
    }
    const now = points(current)
    const before = points(previous)
    const path = list => list.map(p => p.x.toFixed(2) + "," + p.y.toFixed(2)).join(" ")
    const ticks = Array.from({length: 5}, (_, i) => ({value: top - i * step, y: i * 40}))
    const dates = now.filter((point, index) => n <= 7 || index % Math.ceil(n / 6) === 0 && index < n - n / 10 || index === n - 1)
    return {now, before, ticks, dates, path: path(now), comparison: path(before)}
}
