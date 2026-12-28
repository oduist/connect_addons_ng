# -*- coding: utf-8 -*-
"""Callflow scripts: the 8x8 counterpart of Twilio TwiML / Telnyx TeXML
applications.

A script answers a call with a hand-written callflow. Three flavours:

* ``json`` — a Jinja2-templated JSON callflow array;
* ``python`` — Python code building a ``Callflow`` into ``self.callflow``;
* ``model_method`` — delegate to ``env[model].method(request, params)``.

Unlike TeXML applications nothing is created on the 8x8 side: 8x8 has one
VCA webhook per subaccount, and routing happens in Odoo by the dialled
number or the client action id.
"""
import datetime
import json
import logging
import random
import time

import jinja2

from odoo import fields, models, api
from odoo.exceptions import ValidationError
from odoo.addons.connect.models.settings import debug

from .callflow_response import Callflow, as_callflow, pretty_json
from .utils import redact_eightx8_debug_payload

logger = logging.getLogger(__name__)

DEFAULT_JSON = json.dumps([
    {'action': 'say', 'params': {'text': 'Hello from Odoo Connect!'}},
    {'action': 'hangup'},
], indent=2)

DEFAULT_PYTHON = """from odoo.addons.connect_8x8.models.callflow_response import Callflow

# datetime: Python datetime library.
# logger: logger - logger.info('test')
# random: Python random library.
# request: request - dict, the 8x8 webhook payload (source, destination, dtmf...).
# params: params - dict, additional params set by the request handler.
# time: Python time library.
# self: current script recordset.

flow = Callflow()
flow.say('Welcome {} to the world of Connect!'.format(self.env.user.name))
flow.hangup()
self.callflow = flow
"""


class _ScriptProxy:
    """``self`` inside a python script: the record plus a ``callflow`` slot.

    Odoo records use __slots__, so a script cannot set an arbitrary
    attribute on them; the proxy accepts ``self.callflow = flow`` and
    delegates everything else to the record.
    """

    def __init__(self, record):
        object.__setattr__(self, '_record', record)
        object.__setattr__(self, 'callflow', None)

    def __getattr__(self, name):
        return getattr(self._record, name)

    def __setattr__(self, name, value):
        if name == 'callflow':
            object.__setattr__(self, name, value)
        else:
            setattr(self._record, name, value)


class Script(models.Model):
    _name = 'connect.8x8.script'
    _description = '8x8 Callflow Script'
    _order = 'name'

    name = fields.Char(required=True)
    description = fields.Text()
    code_type = fields.Selection([
        ('json', 'JSON callflow'),
        ('python', 'Python'),
        ('model_method', 'model.method'),
    ], help='Type of the script. To call mymodel.render() set mymodel.render as model.method',
        required=True, default='json')
    callflow_json = fields.Text(string='Callflow JSON', default=DEFAULT_JSON)
    python_code = fields.Text('Python Code', groups='connect.group_admin')
    model = fields.Char(groups='connect.group_admin')
    method = fields.Char(groups='connect.group_admin')
    exten = fields.Many2one(
        'connect.8x8.exten', ondelete='set null', readonly=True, copy=False)
    exten_number = fields.Char(related='exten.number')

    @api.constrains('python_code', 'callflow_json', 'code_type')
    def _check_syntax(self):
        for rec in self:
            if rec.code_type == 'python' and rec.python_code:
                # Do not run the script here: it may write records, and it
                # may need the request of a real call.
                try:
                    compile(rec.python_code, '<script>', 'exec')
                except (SyntaxError, ValueError) as e:
                    raise ValidationError(
                        'Invalid Python code: {}'.format(e)) from e
            elif rec.code_type == 'json' and rec.callflow_json:
                # Templated JSON cannot be validated without a request; only
                # check plain JSON (no Jinja markers) for syntax.
                if '{{' not in rec.callflow_json and '{%' not in rec.callflow_json:
                    try:
                        json.loads(rec.callflow_json)
                    except ValueError as e:
                        raise ValidationError(
                            'Invalid callflow JSON: {}'.format(e)) from e

    @api.private
    def render(self, request=None, params=None):
        """Return the callflow of this script as a Callflow."""
        request = dict(request or {})
        params = dict(params or {})
        self = self.sudo()
        self.ensure_one()
        api_url_check = self.env['connect.settings'].check_api_url()
        if api_url_check:
            flow = Callflow()
            flow.say(api_url_check)
            flow.hangup()
            return flow
        if self.code_type == 'json':
            res = self.render_json(request=request, params=params)
        elif self.code_type == 'python':
            res = self.render_python(request=request, params=params)
        else:
            res = getattr(self.env[self.model], self.method)(
                request=request, params=params)
        flow = as_callflow(res)
        if not flow.client_action_id:
            flow.client_action_id = 'script:{}'.format(self.id)
        # A playFile link can be signed.
        debug(self, 'Callflow render result: %s' % pretty_json(
            redact_eightx8_debug_payload(flow.to_dict())))
        return flow

    @api.private
    def render_json(self, request=None, params=None):
        environment = jinja2.Environment()
        template = environment.from_string(self.callflow_json or '[]')
        ctx = dict(request or {})
        ctx.update(params or {})
        try:
            return json.loads(template.render(**ctx))
        except ValueError as e:
            raise ValidationError(
                'Script {} does not render valid JSON: {}'.format(
                    self.name, e)) from e

    @api.private
    def render_python(self, request=None, params=None):
        request = dict(request or {})
        params = dict(params or {})
        proxy = _ScriptProxy(self)
        try:
            # One namespace, as in a module. With separate locals a function
            # defined in the script cannot see its imports or the request.
            exec(self.python_code, {
                'logger': logger,
                'request': request,
                'params': params,
                'Callflow': Callflow,
                'user': self.env.user,
                'context': self.env.context,
                'env': self.env,
                'rec': proxy,
                'self': proxy,
                'pretty_json': pretty_json,
                'random': random,
                'datetime': datetime,
                'time': time,
            })
            return proxy.callflow
        except Exception as e:
            logger.exception('Callflow script render error:')
            raise ValidationError(str(e))

    def create_extension(self):
        self.ensure_one()
        return self.env['connect.8x8.exten'].create_extension(self, self._name)

    @api.onchange('code_type')
    def _set_default_python_code(self):
        if self.code_type == 'python' and not self.python_code:
            self.python_code = DEFAULT_PYTHON
