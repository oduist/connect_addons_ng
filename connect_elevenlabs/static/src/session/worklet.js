/** @odoo-module ignore **/

// Capture mono frames in the audio rendering thread. The main thread
// resamples them to the negotiated rate and handles the WebSocket.
class ConversationInput extends AudioWorkletProcessor {
    constructor() {
        super();
        // Each negotiated rate has an integral number of samples in 20 ms.
        this.frame = new Float32Array(Math.round(sampleRate / 50));
        this.index = 0;
    }

    process(inputs) {
        const input = inputs[0]?.[0];
        if (input) {
            for (const sample of input) {
                this.frame[this.index++] = sample;
                if (this.index === this.frame.length) {
                    this.port.postMessage(this.frame);
                    this.index = 0;
                }
            }
        }
        return true;
    }
}
registerProcessor("connect-elevenlabs-input", ConversationInput);
