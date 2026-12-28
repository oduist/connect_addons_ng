# -*- coding: utf-8 -*-
from odoo import fields, models


class UserCallflowCall(models.Model):
    _name = 'connect.vonage.user_callflow_call'
    _log_access = False
    _description = 'Vonage User Callflow Call'

    call = fields.Many2one('connect.call', required=True, ondelete='cascade')
    callflow = fields.Many2one('connect.vonage.user_callflow', required=True, ondelete='cascade')
    # "<leg uuid>:<status>" of the failed leg that started this step.
    trigger = fields.Char(readonly=True)


class UserCallflow(models.Model):
    _name = 'connect.vonage.user_callflow'
    _description = 'Vonage User Callflow'

    user = fields.Many2one('connect.user', required=True, ondelete='cascade')
    prio = fields.Integer(required=True, default=1)
    callflow_type = fields.Char(string='Type', required=True)
    method = fields.Char(required=True)
