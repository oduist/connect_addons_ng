/** @odoo-module **/

import { Component, useProps, xml } from "@odoo/owl"
import { registry } from "@web/core/registry"
import { standardFieldProps } from "@web/views/fields/standard_field_props"
import { historyRows, selectHistoryRow } from "./history_rows"

class HistoryPreview extends Component {
    props = useProps({ ...standardFieldProps })
    static template = xml`
        <div class="mt-3 mb-2">
            <t t-set="page" t-value="this.preview"/>
            <span t-if="!page" class="text-muted">Run the search again to display the results.</span>
            <t t-else="">
                <div t-if="page.rows.length" class="table-responsive" style="max-height: 23rem">
                    <table class="table table-sm table-hover align-middle text-nowrap">
                        <thead class="sticky-top bg-view">
                            <tr>
                                <th t-if="this.calls">Call SID</th><th t-else="">Message SID</th>
                                <th t-if="this.calls">Started (UTC)</th><th t-else="">Sent (UTC)</th>
                                <th>Direction</th>
                                <th>Status</th>
                                <th t-if="this.calls">Parent Call SID</th>
                                <th class="text-end">Recovery</th>
                            </tr>
                        </thead>
                        <tbody>
                            <tr t-foreach="page.rows" t-as="row" t-key="row.sid"
                                t-att-class="this.selected === row.sid ? 'table-active' : ''">
                                <td class="font-monospace user-select-all" t-out="row.sid"/>
                                <td t-out="row.time"/>
                                <td t-out="row.direction"/>
                                <td><span class="badge rounded-pill text-bg-secondary" t-out="row.status"/></td>
                                <td t-if="this.calls" class="font-monospace user-select-all" t-out="row.parent"/>
                                <td class="text-end">
                                    <button type="button" class="btn btn-link btn-sm"
                                        t-if="row.selectable" t-att-disabled="this.selected === row.sid"
                                        t-on-click.stop="() => this.select(row)">
                                        <t t-if="this.selected === row.sid">Selected</t>
                                        <t t-else="">Use SID</t>
                                    </button>
                                    <span t-else="" class="text-muted">View only</span>
                                </td>
                            </tr>
                        </tbody>
                    </table>
                </div>
                <span t-else="" class="text-muted">No matching records.</span>
                <div t-if="page.more" class="text-muted">More results available. Narrow your filters.</div>
            </t>
        </div>`

    get calls() {
        return this.props.name === "twilio_call_search_result"
    }

    get preview() {
        return historyRows(this.props.record.data[this.props.name], this.calls)
    }

    get selected() {
        return this.props.record.data[this.calls ? "twilio_recover_sid" : "twilio_recover_message_sid"]
    }

    select(row) {
        return selectHistoryRow(this.props.record, this.calls, row)
    }
}

registry.category("fields").add("twilio_history_preview", { component: HistoryPreview, supportedTypes: ["text"] })
