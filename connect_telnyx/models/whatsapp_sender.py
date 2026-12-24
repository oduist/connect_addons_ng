# -*- coding: utf-8 -*-
import logging
from datetime import timedelta

from markupsafe import Markup

from odoo import models, fields, api, release
from odoo.exceptions import ValidationError
if release.version_info[0] >= 19:
    from odoo.models import Constraint

from odoo.addons.connect.models.settings import debug
from .ai_results import IDENTIFIER
from .flow_graph import E164
from .message import sdk_receipt
from .settings import format_connect_response
from .utils import has_errors

logger = logging.getLogger(__name__)


class TelnyxWhatsappSender(models.Model):
    """WhatsApp-enabled Telnyx phone numbers (senders).

    Mirrors the Twilio connect.whatsapp_sender shape (ADR-033). Telnyx
    addresses WhatsApp with plain +E.164 numbers — no whatsapp: prefix.
    """
    _name = 'connect.telnyx.whatsapp_sender'
    _description = 'Telnyx WhatsApp Sender'
    _rec_name = 'number'
    _order = 'number'

    # Core identifiers
    number = fields.Char(required=True, help="Sender phone in E.164, e.g., +1234567890", readonly=True)
    phone_number_id = fields.Char(string='Phone Number ID', index=True, readonly=True)
    messaging_profile_id = fields.Char('Messaging Profile ID', readonly=True, copy=False,
                                       groups='connect.group_admin')
    waba_id = fields.Char(string='Business Account ID', readonly=True)
    status = fields.Char(readonly=True)

    # Convenience fields
    number_id = fields.Many2one('connect.telnyx.number', string='Linked Number', ondelete='set null',
                                help='Matched by phone number if available.', readonly=True)

    # Profile (editable — pushed back to Telnyx on save)
    display_name = fields.Char(string='Display Name', readonly=True)
    profile_about = fields.Char(string='About')
    profile_address = fields.Char(string='Address')
    profile_description = fields.Text(string='Description')
    profile_email = fields.Char(string='Email')
    profile_website = fields.Char(string='Website')

    # Properties
    quality_rating = fields.Char(string='Quality Rating', readonly=True)
    calling_enabled = fields.Boolean(string='WhatsApp Calling Enabled', readonly=True,
        help='Provider status. Review the line and enable the local pilot separately.')

    # Local controls
    active = fields.Boolean(default=True, readonly=True)
    no_sync = fields.Boolean(string='Do not sync', default=False)
    is_default = fields.Boolean(string='Default WhatsApp Sender', help='Used as default when user has no personal sender set.')

    if release.version_info[0] >= 19:
        _number_unique = Constraint('UNIQUE(number)', 'This number already exists!')
    else:
        _sql_constraints = [
            ('number_unique', 'UNIQUE(number)', 'This number already exists!'),
        ]

    @api.constrains('is_default')
    def _check_single_default(self):
        for rec in self:
            if rec.is_default:
                others = self.search([('is_default', '=', True), ('id', '!=', rec.id)], limit=1)
                if others:
                    raise ValidationError('Only one WhatsApp sender can be marked as default.')

    def _prepare_vals_from_api(self, item):
        vals = {
            'number': item.get('phone_number'),
            'phone_number_id': item.get('phone_number_id'),
            'waba_id': item.get('waba_id'),
            'status': item.get('status'),
            'display_name': item.get('display_name'),
            'quality_rating': item.get('quality_rating'),
            'calling_enabled': item.get('calling_enabled') is True,
        }
        if vals.get('number'):
            linked = self.env['connect.telnyx.number'].search(
                [('phone_number', '=', vals['number'])], limit=1)
            if linked:
                vals['number_id'] = linked.id
        return vals

    def _fetch_profile(self, client=None):
        self.ensure_one()
        if self.no_sync:
            return
        try:
            # The WhatsApp resources of the Telnyx SDK prefix their paths
            # with /v2 while the client base URL already ends in /v2, so
            # these endpoints are called through the settings helper.
            response = self.env['connect.settings']._telnyx_api_request(
                'GET', 'whatsapp/phone_numbers/{}/profile'.format(self.number))
            profile = response.get('data') if not has_errors(response) else None
            if not isinstance(profile, dict):
                raise ValidationError('Invalid WhatsApp profile response.')
            if self.phone_number_id and profile.get('phone_number_id', self.phone_number_id) != self.phone_number_id:
                raise ValidationError('Unexpected WhatsApp phone number ID.')
            # Omitted fields are unknown. Only an explicit empty value clears one.
            values = {'profile_' + key: profile[key] for key in
                      ('about', 'address', 'description', 'email', 'website') if key in profile}
            if any(value is not None and not isinstance(value, str) for value in values.values()):
                raise ValidationError('Invalid WhatsApp profile values.')
            if 'profile_id' in profile:
                sid = profile['profile_id']
                if sid is not None and (not isinstance(sid, str) or not IDENTIFIER.fullmatch(sid)):
                    raise ValidationError('Invalid WhatsApp messaging profile ID.')
                values['messaging_profile_id'] = sid or False
            if values:
                self.with_context(skip_telnyx_sync=True).write(values)
        except Exception as e:
            debug(self, 'Cannot fetch WhatsApp profile for {}: {}'.format(
                self.number, e), level='warning')

    def write(self, vals):
        res = super().write(vals)
        if self.env.context.get('skip_telnyx_sync'):
            return res
        if not self.env['connect.settings'].get_param('telnyx_auto_sync'):
            return res
        profile_fields = {'profile_about', 'profile_address', 'profile_description',
                          'profile_email', 'profile_website'}
        if not (profile_fields & set(vals.keys())):
            return res
        for rec in self.filtered(lambda sender: not sender.no_sync):
            try:
                response = self.env['connect.settings']._telnyx_api_request(
                    'PATCH',
                    'whatsapp/phone_numbers/{}/profile'.format(rec.number),
                    payload={key.removeprefix('profile_'): rec[key] or ''
                             for key in profile_fields.intersection(vals)},
                )
                if has_errors(response):
                    raise ValidationError('Telnyx did not confirm the WhatsApp profile update.')
                debug(self, 'WhatsApp profile for {} updated.'.format(rec.number))
            except Exception as e:
                raise ValidationError(format_connect_response(e))
        return res

    @api.model
    def sync(self):
        settings = self.env['connect.settings']
        settings._telnyx_require_admin()
        items = settings._telnyx_inventory('whatsapp/phone_numbers', key='phone_number')
        if any(not E164.fullmatch(number) for number in items):
            raise ValidationError('Invalid WhatsApp phone number in the Telnyx inventory.')
        for number, item in items.items():
            vals = self._prepare_vals_from_api(item)
            vals['active'] = True
            rec = self.with_context(active_test=False).search([('number', '=', number)], limit=1)
            if rec:
                # Respect local no_sync flag: skip updating this record
                if rec.no_sync:
                    continue
                if (rec.phone_number_id != (vals['phone_number_id'] or False)
                        or rec.waba_id != (vals['waba_id'] or False)):
                    vals['messaging_profile_id'] = False
                rec.with_context(skip_telnyx_sync=True).write(vals)
                debug(self, 'Updated a WhatsApp sender {}'.format(rec.number))
            else:
                rec = self.with_context(skip_telnyx_sync=True).create([vals])[0]
                debug(self, 'Created a WhatsApp sender {}'.format(rec.number))
            rec._fetch_profile()
        missing = self.search([('no_sync', '=', False), ('number', 'not in', list(items))])
        # Retain AI endpoints and configured inbound routes for review.
        linked = self.env['connect.telnyx.ai.messaging'].sudo().search([]).mapped('whatsapp_id')
        retained = missing & (linked | missing.sudo().filtered('byon_flow_id'))
        if retained:
            retained.sudo().write({'active': False, 'is_default': False, 'calling_enabled': False})
            missing -= retained
        if missing:
            debug(self, 'Removing missing WhatsApp Senders: {}'.format(', '.join(
                [k.number for k in missing])))
            missing.unlink()
        self.env['connect.settings'].connect_notify('WhatsApp Senders synced')

    def action_sync(self):
        self.sync()
        return True

    @api.model
    def get_default_sender(self, user=None):
        """Return the default WhatsApp sender.
        Preference order:
        - Given user's connect_user.telnyx_whatsapp_sender_id
        - Current env user's connect_user.telnyx_whatsapp_sender_id
        - Sender with is_default = True
        - Any available sender
        """
        connect_user = False
        try:
            if user and getattr(user, '_name', '') == 'connect.user':
                connect_user = user
            elif user and getattr(user, '_name', '') == 'res.users':
                connect_user = user.connect_user
            else:
                connect_user = self.env.user.connect_user
        except Exception:
            connect_user = False
        if connect_user and connect_user.telnyx_whatsapp_sender_id.active:
            return connect_user.telnyx_whatsapp_sender_id
        default = self.search([('is_default', '=', True)], limit=1)
        if default:
            return default
        return self.search([], limit=1)

    def _check_conversation_window(self, recipient):
        """Only a customer's inbound message to this sender opens a reply window."""
        self.ensure_one()
        # Retain the legacy cutoff for rows without a carrier timestamp.
        cutoff = fields.Datetime.now() - timedelta(hours=24)
        messages = self.env['connect.message'].sudo()
        if not messages.search_count(messages._telnyx_history_domain() + [
            ('message_type', '=', 'WhatsApp'),
            ('from_number', '=', recipient),
            ('to_number', '=', self.number),
            ('direction', '=', 'incoming'),
            ('message_sid', '!=', False),
            ('create_date', '>', cutoff),
            '|', ('telnyx_received_at', '=', False), ('telnyx_received_at', '>', cutoff),
            '|', ('telnyx_received_id', '!=', False),
                 ('create_uid', '=', self.env.ref('connect.user_connect_webhook').id),
        ], limit=1):
            raise ValidationError(
                'No open WhatsApp window for this sender and recipient. Select an approved template.')

    def send_whatsapp(self, recipient, body, res_model=None, res_id=None,
                      raise_on_error=True, template=None, template_variables=None):
        """Send a WhatsApp message using this sender and create
        connect.message + chatter.

        Args:
            recipient (str): E.164 phone (e.g., +123456789).
            body (str): Message text (preview text when a template is used).
            res_model (str): Optional model to post to chatter.
            res_id (int): Optional record id to post to chatter.
            raise_on_error (bool): When True raise ValidationError on failures.
            template (connect.telnyx.whatsapp_template): Optional approved template.
            template_variables (list): Ordered body parameter values for the template.
        Returns:
            connect.message record or False on error when raise_on_error=False
        """
        self.ensure_one()
        self.check_access('read')
        if not self.active:
            raise ValidationError('Sync WhatsApp senders and choose an available number.')
        messages = self.env['connect.message']
        messages.check_access('create')
        messages._telnyx_message_document(res_model, res_id)
        self.env['connect.telnyx.ai.messaging']._check_manual_sender('whatsapp', self)
        if not E164.fullmatch(self.number or '') or not isinstance(recipient, str) or not E164.fullmatch(recipient):
            raise ValidationError('Enter full international WhatsApp numbers.')
        if template:
            if (not isinstance(template, models.BaseModel) or template._name != 'connect.telnyx.whatsapp_template'
                    or len(template) != 1):
                raise ValidationError('Select one approved WhatsApp template.')
            template = self.env[template._name].browse(template.id)
            template.check_access('read')
            if (not template.exists() or template.status != 'APPROVED' or not template.telnyx_id
                    or not self.waba_id or template.waba_id != self.waba_id):
                raise ValidationError('Select an approved template for this WhatsApp Business Account.')
        else:
            self._check_conversation_window(recipient)
        # A lost response can follow acceptance. Do not replay a billable POST.
        client = self.env['connect.settings'].get_telnyx_client().with_options(max_retries=0)
        if template:
            whatsapp_message = {
                'type': 'template',
                'template': template._as_message_template(template_variables),
            }
        else:
            whatsapp_message = {
                'type': 'text',
                'text': {'body': body or ''},
            }
        # Telnyx requires the sender's messaging profile for numbers without SMS.
        profile = self.sudo().messaging_profile_id
        self.env['connect.telnyx.sms.dispatch']._reserve_wizard(self.env.context.get('telnyx_single'))
        try:
            response = client.messages.whatsapp(
                from_=self.number,
                to=recipient,
                whatsapp_message=whatsapp_message,
                type='WHATSAPP',
                **({'messaging_profile_id': profile} if profile else {}),
            )
            message = response.data
        except Exception as e:
            if raise_on_error:
                raise ValidationError(
                    'Unable to send WhatsApp message: {}'.format(
                        format_connect_response(e)))
            logger.error('Unable to send WhatsApp message to %s via %s: %s',
                         recipient, self.number, e)
            return False
        if not message or not message.id:
            if raise_on_error:
                raise ValidationError('WhatsApp API did not return a message ID.')
            logger.error('WhatsApp API did not return a message ID for recipient %s', recipient)
            return False

        # Create connect.message record mirroring ConnectMessage.send
        try:
            receipt = sdk_receipt(message, 'WHATSAPP', self.number, recipient, profile)
        except ValidationError:
            if raise_on_error:
                raise
            return False

        sender_user = self.env.user
        partner = self.env['res.partner'].get_partner_by_number(recipient)
        msg_vals = {
            'message_type': 'WhatsApp',
            'to_number': recipient,
            'from_number': self.number,
            'body': body,
            'sender_user': sender_user.id,
            'partner': partner.id if partner else False,
            'res_model': res_model,
            'res_id': res_id,
            **receipt,
            'message_sid': message.id,
        }
        msg = messages.with_context({}).sudo().create(msg_vals)

        # Post to chatter if relevant
        if res_model and res_id:
            chatter_message = Markup("<div class='d-flex flex-row'>"
                                     "<p class='px-1'>{}</p></div>").format(body or '')
            self.chatter_post(res_model, res_id, self.env.user.partner_id.id, chatter_message)
        return msg

    @api.private
    def chatter_post(self, res_model, res_id, author, body):
        try:
            mt_note = self.env.ref('mail.mt_note').id
            obj = self.env[res_model].browse(res_id)
            if hasattr(obj, 'message_post'):
                chatter = obj.with_context(mail_create_nosubscribe=True).message_post(
                    body=body,
                    subtype_id=mt_note,
                    message_type='WhatsApp',
                    author_id=author,
                )
                self.env['mail.notification'].with_context({}).sudo().create([{
                    'author_id': chatter.author_id.id,
                    'mail_message_id': chatter.id,
                    'res_partner_id': chatter.author_id.id,
                    'sms_number': self.number,
                    'notification_type': 'WhatsApp',
                    'is_read': True,
                    'notification_status': 'ready',
                }])
                self.env['connect.settings'].connect_reload_view(res_model)
        except Exception as e:
            logger.warning('Failed to post WhatsApp chatter message on %s,%s: %s', res_model, res_id, e)
