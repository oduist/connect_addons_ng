/** @odoo-module **/
"use strict"

import {AutoComplete} from "@web/core/autocomplete/autocomplete"
import {_t} from "@web/core/l10n/translation"
import {registry} from "@web/core/registry"
import {useService} from "@web/core/utils/hooks"
import {Component, onWillStart, useEffect, useState} from "@odoo/owl"
import {standardFieldProps} from "@web/views/fields/standard_field_props"

export class TelnyxVoiceField extends Component {
    static template = "connect_telnyx.TelnyxVoiceField"
    static components = {AutoComplete}
    static props = {
        ...standardFieldProps,
        languageField: {type: String},
        providerField: {type: String},
        speedField: {type: String, optional: true},
        textField: {type: String, optional: true},
    }

    setup() {
        this.orm = useService("orm")
        this.notification = useService("notification")
        this.state = useState({displayValue: this.rawValue, revision: 0, playing: false})
        this.audio = null
        onWillStart(() => this.loadDisplayValue())
        useEffect(() => () => this.stopSample(), () => [this.props.record, ...this.sampleParams])
        useEffect(
            (voiceId) => {
                if (voiceId !== this.state.voiceId) {
                    this.loadDisplayValue()
                }
            },
            () => [this.rawValue]
        )
    }

    get rawValue() {
        return this.props.record.data[this.props.name] || ""
    }

    get language() {
        return this.props.record.data[this.props.languageField] || ""
    }

    get provider() {
        return this.props.record.data[this.props.providerField] || ""
    }

    get placeholder() {
        if (!this.language || !this.provider) {
            return _t("Choose a language and provider first")
        }
        return _t("Search voices by name, gender, or Telnyx ID")
    }

    get sources() {
        return [{
            placeholder: _t("Loading voices..."),
            options: (search) => this.loadOptions(search),
        }]
    }

    async loadDisplayValue() {
        const voiceId = this.rawValue
        this.state.voiceId = voiceId
        if (!voiceId) {
            this.state.displayValue = ""
            this.state.revision++
            return
        }
        const option = await this.orm.call(
            this.props.record.resModel, "telnyx_get_voice_label", [voiceId]
        )
        if (this.rawValue === voiceId) {
            this.state.displayValue = this.formatOption(option)
            this.state.revision++
        }
    }

    async loadOptions(search) {
        if (!this.language || !this.provider) {
            return []
        }
        const options = await this.orm.call(
            this.props.record.resModel,
            "telnyx_get_voice_options",
            [this.language, this.provider, search, 80]
        )
        return options.map((option) => ({
            label: this.formatOption(option),
            onSelect: () => this.selectOption(option),
        }))
    }

    formatOption(option) {
        if (!option?.details || option.details === option.label) {
            return option?.label || ""
        }
        return `${option.label} - ${option.details}`
    }

    async selectOption(option) {
        this.stopSample()
        this.state.displayValue = this.formatOption(option)
        this.state.voiceId = option.value
        await this.props.record.update({[this.props.name]: option.value})
    }

    resetUnselectedInput({inputValue}) {
        if (inputValue !== this.state.displayValue) {
            this.state.revision++
        }
    }

    stopSample() {
        this.pendingSample = null
        if (this.audio) {
            this.audio.pause()
            this.audio = null
        }
        this.state.playing = false
    }

    get sampleParams() {
        const {record, speedField, textField} = this.props
        return [
            this.rawValue,
            speedField ? record.data[speedField] : 1,
            textField ? record.data[textField] || false : false,
        ]
    }

    /**
     * Play a Telnyx sample of the selected voice. Telnyx validates the voice
     * and the speed here exactly as it does for the assistant greeting, so an
     * unusable combination is reported while the form is still open.
     */
    async playSample() {
        if (this.state.playing || !this.rawValue) {
            return
        }
        this.stopSample()
        const params = this.sampleParams
        const speed = params[1]
        if (!Number.isFinite(speed) || speed < 0.5 || speed > 1.5) {
            this.notification.add(_t("Voice speed must be between 0.5 and 1.5."), {type: "warning"})
            return
        }
        this.state.playing = true
        this.pendingSample = params
        let result
        try {
            result = await this.orm.call(
                this.props.record.resModel,
                "telnyx_preview_voice",
                params
            )
        } catch (error) {
            if (this.pendingSample !== params) return
            this.stopSample()
            throw error
        }
        if (this.pendingSample !== params) return
        this.pendingSample = null
        if (this.sampleParams.some((value, i) => value !== params[i])) {
            this.stopSample()
            return
        }
        const audio = new Audio(`data:audio/mpeg;base64,${result.audio}`)
        this.audio = audio
        // A decoding failure can fire both an error event and a rejected play promise.
        const failed = (error) => {
            if (this.audio !== audio) {
                return
            }
            this.stopSample()
            this.notification.add(
                error.name === "NotAllowedError"
                    ? _t("Allow audio playback for this website and try again.")
                    : _t("The browser could not play this voice sample. Try another voice."),
                {type: "warning"}
            )
        }
        audio.addEventListener("ended", () => {
            if (this.audio === audio) {
                this.stopSample()
            }
        })
        audio.addEventListener("error", failed)
        try {
            await audio.play()
        } catch (error) {
            failed(error)
        }
    }
}

export const telnyxVoiceField = {
    component: TelnyxVoiceField,
    displayName: _t("Telnyx Voice"),
    supportedTypes: ["char"],
    supportedOptions: [
        {
            label: _t("Language filter field"),
            name: "language_field",
            type: "field",
            availableTypes: ["selection"],
        },
        {
            label: _t("Provider filter field"),
            name: "provider_field",
            type: "field",
            availableTypes: ["selection"],
        },
        {
            label: _t("Voice speed field"),
            name: "speed_field",
            type: "field",
            availableTypes: ["float"],
        },
        {
            label: _t("Sample text field"),
            name: "text_field",
            type: "field",
            availableTypes: ["char", "text"],
        },
    ],
    extractProps: ({attrs: {options = {}}}) => ({
        languageField: options.language_field || "telnyx_system_voice_language",
        providerField: options.provider_field || "telnyx_system_voice_provider",
        speedField: options.speed_field || "",
        textField: options.text_field || "",
    }),
}

registry.category("fields").add("telnyx_voice", Object.assign(TelnyxVoiceField, telnyxVoiceField))
