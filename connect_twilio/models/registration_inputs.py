"""Explicit Twilio registration fields. No provider payloads supplied by RPC."""

import re
from urllib.parse import urlsplit

from odoo.addons.connect.compat import check_access
from odoo import fields, models
from odoo.exceptions import ValidationError

from .catalog import ADMIN
from .twilio_api import valid_sid, validate_origin
from .whatsapp import is_phone

ACTIONS = [
    ('brands', 'Brands · list'), ('brand', 'Brand · check status'), ('new_brand', 'Brand · register'),
    ('retry_brand', 'Brand · resubmit'), ('otp', 'Sole proprietor · request SMS OTP'),
    ('vettings', 'Vetting · list'), ('vetting', 'Vetting · check status'), ('new_vetting', 'Vetting · submit'),
    ('purposes', 'Services · list use cases'), ('uses', 'Campaigns · available use cases for brand'),
    ('campaigns', 'Campaigns · list by service'), ('campaign', 'Campaign · check status'),
    ('new_campaign', 'Campaign · register'), ('edit_campaign', 'Campaign · correct and resubmit'),
    ('external', 'Campaign · link external registration'), ('drop_campaign', 'Campaign · delete association'),
    ('verifications', 'Toll-Free · list'), ('verification', 'Toll-Free · check status'),
    ('new_verification', 'Toll-Free · submit'), ('edit_verification', 'Toll-Free · correct and resubmit'),
    ('drop_verification', 'Toll-Free · delete verification'),
]
BRAND_ACTIONS = {'brand', 'retry_brand', 'otp', 'vettings', 'vetting', 'new_vetting', 'uses', 'new_campaign'}
SERVICE_ACTIONS = {'uses', 'campaigns', 'campaign', 'new_campaign', 'edit_campaign', 'external', 'drop_campaign'}
TF_STATES = ('PENDING_REVIEW', 'IN_REVIEW', 'TWILIO_APPROVED', 'TWILIO_REJECTED')
COMPANY_TYPES = ('PRIVATE_PROFIT', 'PUBLIC_PROFIT', 'NON_PROFIT', 'GOVERNMENT', 'SOLE_PROPRIETOR')
OPT_INS = ('VERBAL', 'WEB_FORM', 'PAPER_FORM', 'VIA_TEXT', 'MOBILE_QR_CODE')
VETTERS = [('campaign-verify', 'Campaign Verify'), ('aegis', 'Aegis')]


def choices(values):
    return [(v, v.replace('_', ' ').capitalize()) for v in values]


def clean(value, label, size=1600, *, minimum=1):
    text = (value or '').strip()
    if not minimum <= len(text) <= size or re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', text):
        raise ValidationError('%s must have between %s and %s characters.' % (label, minimum, size))
    return text


def identifier(value, prefix):
    if not valid_sid(value, prefix):
        raise ValidationError('Enter the complete %s SID from Twilio.' % prefix)
    return value


def link(url):
    validate_origin(url)
    if len(url) > 2048 or urlsplit(url).password:
        raise ValidationError('Enter a public HTTPS URL with no credentials.')
    return url


def lines(text, label, *, minimum=1, maximum=20, size=1600):
    items = [clean(v, label, size) for v in (text or '').splitlines() if v.strip()]
    if not minimum <= len(items) <= maximum or len(items) != len(set(items)):
        raise ValidationError('Enter %s to %s distinct values for %s, one per line.' % (minimum, maximum, label))
    return items


def country(code):
    if not re.fullmatch('[A-Z]{2}', code or ''):
        raise ValidationError('Use uppercase two-letter country codes.')
    return code


def email(value):
    if not re.fullmatch(r'[^@,\s<>]+@[^@,\s<>]+\.[^@,\s<>]+', value or '') or len(value) > 254:
        raise ValidationError('Enter one valid email address for each contact.')
    return value


class RegistrationInputs(models.Model):
    _inherit = 'connect.settings'

    twilio_reg_operation = fields.Selection(ACTIONS, 'Operation', default='brands', groups=ADMIN)
    twilio_reg_service = fields.Many2one('connect.twilio.messaging.service', 'Messaging Service',
                                         groups=ADMIN, ondelete='set null')
    twilio_reg_brand = fields.Char('Brand SID', groups=ADMIN)
    twilio_reg_customer = fields.Char('Customer Profile SID', groups=ADMIN)
    twilio_reg_profile = fields.Char('A2P Profile SID', groups=ADMIN)
    twilio_reg_brand_type = fields.Selection([('STANDARD', 'Standard'), ('SOLE_PROPRIETOR', 'Sole proprietor')],
                                             'Brand type', groups=ADMIN)
    twilio_reg_mock = fields.Boolean('Mock registration', groups=ADMIN,
        help='Twilio creates a mock brand. This is still a remote write.')
    twilio_reg_skip_vetting = fields.Boolean('Skip automatic secondary vetting', groups=ADMIN)
    twilio_reg_vetting = fields.Char('Brand vetting SID', groups=ADMIN)
    twilio_reg_vetter = fields.Selection(VETTERS, 'Vetting provider', groups=ADMIN)
    twilio_reg_token = fields.Char('Vetting ID or token', groups=ADMIN, copy=False)
    twilio_reg_campaign = fields.Char('Twilio campaign SID', groups=ADMIN)
    twilio_reg_external = fields.Char('External TCR campaign ID', groups=ADMIN)
    twilio_reg_migrate = fields.Boolean('CNP migration', groups=ADMIN)
    twilio_reg_use = fields.Char('Campaign use case', groups=ADMIN)
    twilio_reg_description = fields.Text('Campaign description', groups=ADMIN)
    twilio_reg_flow = fields.Text('How recipients opt in', groups=ADMIN)
    twilio_reg_samples = fields.Text('Message samples', groups=ADMIN)
    twilio_reg_links = fields.Boolean('Includes links', groups=ADMIN)
    twilio_reg_phones = fields.Boolean('Includes phone numbers', groups=ADMIN)
    twilio_reg_subscriber = fields.Boolean('Subscriber opt-in', groups=ADMIN)
    twilio_reg_age = fields.Boolean('Age-gated content', groups=ADMIN)
    twilio_reg_lending = fields.Boolean('Direct lending', groups=ADMIN)
    twilio_reg_opt_in = fields.Text('Opt-in message', groups=ADMIN)
    twilio_reg_opt_out = fields.Text('Opt-out message', groups=ADMIN)
    twilio_reg_help = fields.Text('Help message', groups=ADMIN)
    twilio_reg_in_words = fields.Text('Opt-in keywords', groups=ADMIN)
    twilio_reg_out_words = fields.Text('Opt-out keywords', groups=ADMIN)
    twilio_reg_help_words = fields.Text('Help keywords', groups=ADMIN)
    twilio_reg_privacy = fields.Char('Privacy policy URL', groups=ADMIN)
    twilio_reg_terms = fields.Char('Terms and conditions URL', groups=ADMIN)
    twilio_reg_number = fields.Many2one('connect.twilio.number', 'Toll-free number', groups=ADMIN,
                                        ondelete='set null')
    twilio_reg_verification = fields.Char('Verification SID', groups=ADMIN)
    twilio_reg_reference = fields.Char('External reference ID', groups=ADMIN)
    twilio_reg_trust = fields.Char('Trust product SID', groups=ADMIN)
    twilio_reg_filter = fields.Selection(choices(TF_STATES), 'Verification status', groups=ADMIN)
    twilio_reg_business = fields.Char('Legal business name', groups=ADMIN)
    twilio_reg_website = fields.Char('Business website', groups=ADMIN)
    twilio_reg_notify = fields.Char('Notification email', groups=ADMIN)
    twilio_reg_categories = fields.Text('Use case categories', groups=ADMIN)
    twilio_reg_summary = fields.Text('Use case summary', groups=ADMIN)
    twilio_reg_sample = fields.Text('Production message sample', groups=ADMIN)
    twilio_reg_images = fields.Text('Opt-in evidence URLs', groups=ADMIN)
    twilio_reg_opt_type = fields.Selection(choices(OPT_INS), 'Opt-in type', groups=ADMIN)
    twilio_reg_volume = fields.Char('Monthly message volume', groups=ADMIN)
    twilio_reg_street = fields.Char('Street address', groups=ADMIN)
    twilio_reg_street2 = fields.Char('Street address 2', groups=ADMIN)
    twilio_reg_city = fields.Char('City', groups=ADMIN)
    twilio_reg_state = fields.Char('State or region', groups=ADMIN)
    twilio_reg_postal = fields.Char('Postal code', groups=ADMIN)
    twilio_reg_country = fields.Char('Business country', size=2, groups=ADMIN)
    twilio_reg_more = fields.Text('Additional information', groups=ADMIN)
    twilio_reg_first = fields.Char('Contact first name', groups=ADMIN)
    twilio_reg_last = fields.Char('Contact last name', groups=ADMIN)
    twilio_reg_email = fields.Char('Business contact email', groups=ADMIN)
    twilio_reg_phone = fields.Char('Business contact phone', groups=ADMIN)
    twilio_reg_reason = fields.Text('Reason for correction', groups=ADMIN)
    twilio_reg_type = fields.Selection(choices(COMPANY_TYPES), 'Business type', groups=ADMIN)
    twilio_reg_business_id = fields.Char('Business registration number', groups=ADMIN)
    twilio_reg_authority = fields.Char('Registration authority', groups=ADMIN)
    twilio_reg_jurisdiction = fields.Char('Registration country', size=2, groups=ADMIN)
    twilio_reg_business_phone = fields.Char('Registered business phone', groups=ADMIN)
    twilio_reg_dba = fields.Char('Doing business as', groups=ADMIN)
    twilio_reg_political = fields.Boolean('Use Campaign Verify for this toll-free application', groups=ADMIN)

    def _registration_phone(self):
        number = self.twilio_reg_number
        if not number or number.twilio_account_sid != self.account_sid or number.is_ignored:
            raise ValidationError('Choose a linked toll-free number from this account.')
        check_access(number, 'read')
        return identifier(number.sid, 'PN')

    def _registration_urls(self):
        urls = {}
        if self.twilio_reg_privacy:
            urls['privacy_policy_url'] = link(self.twilio_reg_privacy)
        if self.twilio_reg_terms:
            urls['terms_and_conditions_url'] = link(self.twilio_reg_terms)
        return urls

    def _registration_campaign(self, *, new):
        data = dict(description=clean(self.twilio_reg_description, 'Description', 4096, minimum=40),
                    message_flow=clean(self.twilio_reg_flow, 'Opt-in flow', 2048, minimum=40),
                    message_samples=lines(self.twilio_reg_samples, 'message samples', minimum=2, maximum=5, size=1024),
                    has_embedded_links=self.twilio_reg_links, has_embedded_phone=self.twilio_reg_phones,
                    age_gated=self.twilio_reg_age, direct_lending=self.twilio_reg_lending,
                    **self._registration_urls())
        if any(len(sample) < 20 for sample in data['message_samples']):
            raise ValidationError('Each campaign sample must be at least 20 characters long.')
        if new:
            data.update(brand_registration_sid=identifier(self.twilio_reg_brand, 'BN'),
                        us_app_to_person_usecase=clean(self.twilio_reg_use, 'Use case', 80),
                        subscriber_opt_in=self.twilio_reg_subscriber)
            for name, prefix in [('opt_in', 'in'), ('opt_out', 'out'), ('help', 'help')]:
                value = self['twilio_reg_' + name]
                keywords = self['twilio_reg_' + prefix + '_words']
                if value:
                    data[name + '_message'] = clean(value, 'Keyword reply', 320)
                if keywords:
                    data[name + '_keywords'] = lines(keywords, 'keywords', size=80)
        return data

    def _registration_tollfree(self, *, new):
        if not self.twilio_reg_type or not self.twilio_reg_opt_type:
            raise ValidationError('Choose the business type and opt-in method.')
        data = dict(business_name=clean(self.twilio_reg_business, 'Legal name', 256),
                    business_website=link(self.twilio_reg_website), notification_email=email(self.twilio_reg_notify),
                    use_case_categories=lines(self.twilio_reg_categories, 'categories', size=80),
                    use_case_summary=clean(self.twilio_reg_summary, 'Use case summary'),
                    production_message_sample=clean(self.twilio_reg_sample, 'Production sample'),
                    opt_in_image_urls=[link(v) for v in lines(self.twilio_reg_images, 'evidence URLs', size=2048)],
                    opt_in_type=self.twilio_reg_opt_type, message_volume=clean(self.twilio_reg_volume, 'Volume', 32),
                    business_type=self.twilio_reg_type, age_gated_content=self.twilio_reg_age,
                    **self._registration_urls())
        if new:
            data['tollfree_phone_number_sid'] = self._registration_phone()
            if self.twilio_reg_customer:
                data['customer_profile_sid'] = identifier(self.twilio_reg_customer, 'BU')
            if self.twilio_reg_reference:
                data['external_reference_id'] = clean(self.twilio_reg_reference, 'External reference', 128)
        else:
            data['edit_reason'] = clean(self.twilio_reg_reason, 'Reason for correction')
        if self.twilio_reg_type != 'SOLE_PROPRIETOR' or self.twilio_reg_business_id:
            data.update(business_registration_number=clean(self.twilio_reg_business_id, 'Registration number', 128),
                        business_registration_authority=clean(self.twilio_reg_authority, 'Registration authority', 40),
                        business_registration_country=country(self.twilio_reg_jurisdiction))
        for key, name in [('business_street_address', 'street'), ('business_street_address2', 'street2'),
                          ('business_city', 'city'), ('business_state_province_region', 'state'),
                          ('business_postal_code', 'postal'), ('additional_information', 'more'),
                          ('business_contact_first_name', 'first'), ('business_contact_last_name', 'last'),
                          ('doing_business_as', 'dba'), ('opt_in_confirmation_message', 'opt_in'),
                          ('help_message_sample', 'help')]:
            value = self['twilio_reg_' + name]
            if value:
                data[key] = clean(value, key.replace('_', ' '))
        if self.twilio_reg_country:
            data['business_country'] = country(self.twilio_reg_country)
        if self.twilio_reg_email:
            data['business_contact_email'] = email(self.twilio_reg_email)
        for key, phone in [('business_contact_phone', self.twilio_reg_phone),
                           ('business_registration_phone_number', self.twilio_reg_business_phone)]:
            if phone:
                if not is_phone(phone):
                    raise ValidationError('Use an international phone number starting with +.')
                data[key] = phone
        if self.twilio_reg_in_words:
            data['opt_in_keywords'] = lines(self.twilio_reg_in_words, 'opt-in keywords', size=80)
        if self.twilio_reg_political:
            data.update(vetting_provider='CAMPAIGN_VERIFY',
                        vetting_id=clean(self.twilio_reg_token, 'Campaign Verify token', 4096))
        return data
