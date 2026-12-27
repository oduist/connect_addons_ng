/** @odoo-module **/

// Odoo 16 sends a batch of typed notifications through one event.
const listeners = new WeakMap()

export function subscribe(bus, type, callback) {
    const listener = ({detail}) => {
        for (const event of detail) {
            if (event.type === type) callback(event.payload)
        }
    }
    listeners.set(callback, listener)
    bus.addEventListener("notification", listener)
}

export function unsubscribe(bus, type, callback) {
    const listener = listeners.get(callback)
    if (listener) {
        bus.removeEventListener("notification", listener)
        listeners.delete(callback)
    }
}
