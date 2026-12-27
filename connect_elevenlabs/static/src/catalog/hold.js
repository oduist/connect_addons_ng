/** @odoo-module **/

// FreeSWITCH can read linear PCM WAV without an MP3 codec or external URL.
export function telephoneWav(buffer) {
    if (buffer.sampleRate !== 8000 || !buffer.length || !buffer.numberOfChannels) {
        throw new Error("Expected decoded 8 kHz audio.");
    }
    const audio = new ArrayBuffer(44 + 2 * buffer.length);
    const data = new DataView(audio);
    const bytes = new Uint8Array(audio);
    const encoder = new TextEncoder();
    bytes.set(encoder.encode("RIFF"), 0);
    data.setUint32(4, audio.byteLength - 8, true);
    bytes.set(encoder.encode("WAVEfmt "), 8);
    data.setUint32(16, 16, true);
    data.setUint16(20, 1, true);
    data.setUint16(22, 1, true);
    data.setUint32(24, 8000, true);
    data.setUint32(28, 16000, true);
    data.setUint16(32, 2, true);
    data.setUint16(34, 16, true);
    bytes.set(encoder.encode("data"), 36);
    data.setUint32(40, audio.byteLength - 44, true);
    const channels = Array.from({ length: buffer.numberOfChannels }, (_, i) => buffer.getChannelData(i));
    for (let i = 0; i < buffer.length; i++) {
        let sum = 0;
        for (const channel of channels) {
            sum += channel[i];
        }
        const sample = Math.round(sum / channels.length * 32768);
        data.setInt16(44 + 2 * i, Math.max(-32768, Math.min(32767, sample)), true);
    }
    return audio;
}
