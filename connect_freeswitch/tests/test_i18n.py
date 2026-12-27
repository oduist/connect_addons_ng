# -*- coding: utf-8 -*-
"""Softphone i18n catalog tests (ADR-154).

Loads the shipped po files and reads them back through the loader that
the Odoo 15 web client uses for JS/OWL terms. A malformed po
entry (missing ``#. module:`` comment, bad occurrence line) would make
the loader fail or silently drop the term — both are caught here.
"""
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install', 'connect_freeswitch')
class TestSoftphoneI18n(TransactionCase):
    # fr_CH proves the base-language fallback (fr.po). Odoo 15 has no it_CH.
    LANGS = ['de_DE', 'fr_CH', 'it_IT', 'ru_RU']
    EXPECTED = [
        'Ready', 'Incoming call', 'Enter number', 'Free',
        'No parking slots configured.', 'Show password',
    ]

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        for lang in cls.LANGS:
            cls.env['res.lang']._activate_lang(lang)
        cls.env['ir.translation']._load_module_terms(['connect_freeswitch'], cls.LANGS)

    def test_web_translations_load(self):
        for lang in self.LANGS:
            bundle, _params = self.env['ir.translation'].get_translations_for_webclient(
                ['connect_freeswitch'], lang)
            messages = {m['id']: m['string'] for m in bundle['connect_freeswitch']['messages']}
            for msgid in self.EXPECTED:
                self.assertTrue(messages.get(msgid), '%s: missing %r' % (lang, msgid))

    def test_python_translations_load(self):
        for lang in self.LANGS:
            self.assertTrue(self.env['ir.translation'].search([
                ('module', '=', 'connect_freeswitch'), ('lang', '=', lang),
                ('type', '=', 'code'), ('src', '=', 'Call parked on slot %s'),
                ('value', '!=', False)]), '%s: missing python term' % lang)
