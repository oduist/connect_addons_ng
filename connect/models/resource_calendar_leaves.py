# -*- coding: utf-8 -*-
from odoo import api, fields, models


class ResourceCalendarLeaves(models.Model):
    _inherit = 'resource.calendar.leaves'

    prompt_message = fields.Text(
        help='Optional message played to callers when an inbound call '
             'arrives during this public holiday / closure.')

    def _schedule_affected_calendars(self):
        """Calendars whose connect.schedule slots depend on these leaves.

        Schedules only consider global leaves (global_leave_ids, i.e.
        resource_id=False), so resource-specific leaves (e.g. employee
        time off from hr_holidays) never change any schedule and must not
        trigger a slot rebuild. A global leave without a calendar applies to
        every calendar.
        """
        leaves = self.filtered(lambda l: not l.resource_id)
        if any(not leave.calendar_id for leave in leaves):
            return self.env['connect.schedule'].sudo().search([]).calendar_id
        return leaves.calendar_id

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        self.env['connect.schedule'].sudo().regenerate_slots_for_calendars(
            records._schedule_affected_calendars())
        return records

    def write(self, vals):
        calendars_before = self._schedule_affected_calendars()
        res = super().write(vals)
        self.env['connect.schedule'].sudo().regenerate_slots_for_calendars(
            calendars_before | self._schedule_affected_calendars())
        return res

    def unlink(self):
        calendars = self._schedule_affected_calendars()
        res = super().unlink()
        self.env['connect.schedule'].sudo().regenerate_slots_for_calendars(calendars)
        return res


class ResourceCalendar(models.Model):
    _inherit = 'resource.calendar'

    def write(self, vals):
        # Rebuild once per save instead of once per edited attendance line.
        res = super(ResourceCalendar, self.with_context(
            connect_skip_attendance_slots=True)).write(vals)
        # Odoo 15 also writes to unsaved calendars from its form onchanges.
        if set(vals) - {'name'} and any(self._ids):
            self.env['connect.schedule'].sudo().regenerate_slots_for_calendars(self)
        return res


class ResourceCalendarAttendance(models.Model):
    _inherit = 'resource.calendar.attendance'

    def _connect_regenerate_slots(self, calendars):
        if not self.env.context.get('connect_skip_attendance_slots'):
            self.env['connect.schedule'].sudo().regenerate_slots_for_calendars(calendars)

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        records._connect_regenerate_slots(records.calendar_id)
        return records

    def write(self, vals):
        calendars_before = self.calendar_id
        res = super().write(vals)
        self._connect_regenerate_slots(calendars_before | self.calendar_id)
        return res

    def unlink(self):
        calendars = self.calendar_id
        res = super().unlink()
        self._connect_regenerate_slots(calendars)
        return res
