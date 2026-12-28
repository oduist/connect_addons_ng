from odoo.addons.connect.compat import check_access, filtered_access, has_access
from odoo.tests import tagged, new_test_user
from odoo.exceptions import AccessError

from .common import ConnectTestCommon


@tagged('at_install', '-post_install')
class TestAccessRights(ConnectTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.connect_admin_user = cls._create_connect_user('aradmin', cls.admin_user)

        cls.connect_user_user = new_test_user(
            cls.env,
            login='ar_connect_user',
            groups='base.group_user,connect.group_user',
        )
        cls.connect_admin = new_test_user(
            cls.env,
            login='ar_connect_admin',
            groups='base.group_user,connect.group_admin',
        )
        cls.webhook_user = new_test_user(
            cls.env,
            login='ar_connect_webhook',
            groups='base.group_user,connect.group_webhook',
        )
        # A connect.user owned by the plain Connect User, so the
        # "own records only" record rules let that user see it.
        cls.connect_user_own = cls._create_connect_user(
            'arown', cls.connect_user_user)

    # --- connect.call ---
    # group_user is restricted to its own calls by rule_connect_call_user
    # (caller_user / answered_user / called_users == user), so the records
    # under test are linked to connect_user_user.

    def test_combined_model_and_record_access(self):
        own = self._create_call(caller_user=self.connect_user_user.id)
        other = self._create_call(caller_user=self.connect_admin.id)
        calls = (own | other).with_user(self.connect_user_user)
        self.assertEqual(filtered_access(calls, 'read'), own)
        self.assertFalse(has_access(calls, 'read'))
        with self.assertRaises(AccessError):
            check_access(calls, 'read')
        self.assertFalse(has_access(calls.browse(), 'unlink'))
        self.assertFalse(filtered_access(calls, 'unlink'))
        self.assertTrue(has_access(calls.with_user(self.connect_admin), 'read'))

    def test_role_category_reference(self):
        self.assertEqual(self.env.ref('connect.module_connect_privilege'),
                         self.env.ref('connect.group_user').category_id)

    def test_call_user_can_read(self):
        """Connect user can read their own calls."""
        call = self._create_call(caller_user=self.connect_user_user.id)
        call.with_user(self.connect_user_user).read(['caller'])

    def test_call_user_can_create(self):
        """Connect user can create their own calls."""
        self.env['connect.call'].with_user(self.connect_user_user).with_context(
            tracking_disable=True,
        ).create({
            'caller': '+15550001111',
            'called': '+15550002222',
            'status': 'ringing',
            'direction': 'incoming',
            'caller_user': self.connect_user_user.id,
        })

    def test_call_user_cannot_unlink(self):
        """Connect user cannot delete calls."""
        call = self._create_call()
        with self.assertRaises(AccessError):
            call.with_user(self.connect_user_user).unlink()

    def test_call_admin_can_unlink(self):
        """Connect admin can delete calls."""
        call = self._create_call()
        call.with_user(self.connect_admin).unlink()

    # --- connect.channel ---

    def test_channel_user_can_read(self):
        """Connect user can read their own channels."""
        channel = self._create_channel(
            'ar_ch1', caller_user=self.connect_user_user.id)
        channel.with_user(self.connect_user_user).read(['sid'])

    def test_channel_user_cannot_create(self):
        """Connect user cannot create channels."""
        with self.assertRaises(AccessError):
            self.env['connect.channel'].with_user(self.connect_user_user).with_context(
                tracking_disable=True,
            ).create({
                'sid': 'ar_ch_fail',
                'caller': '+15550001111',
                'called': '+15550002222',
                'status': 'ringing',
                'technical_direction': 'inbound',
            })

    def test_channel_admin_can_create(self):
        """Connect admin can create channels."""
        self.env['connect.channel'].with_user(self.connect_admin).with_context(
            tracking_disable=True,
        ).create({
            'sid': 'ar_ch_admin',
            'caller': '+15550001111',
            'called': '+15550002222',
            'status': 'ringing',
            'technical_direction': 'inbound',
        })

    # --- connect.user ---

    def test_connect_user_user_can_read(self):
        """Connect user can read their own connect.user record."""
        self.connect_user_own.with_user(self.connect_user_user).read(['name'])

    def test_connect_user_user_cannot_create(self):
        """Connect user cannot create connect.user."""
        other = new_test_user(self.env, login='ar_unauthorized')
        with self.assertRaises(AccessError):
            self.env['connect.user'].with_user(self.connect_user_user).with_context(
                no_clear_cache=True,
            ).create({'user': other.id})

    def test_connect_user_admin_can_create(self):
        """Connect admin can create connect.user."""
        other = new_test_user(self.env, login='ar_admincreated')
        self.env['connect.user'].with_user(self.connect_admin).with_context(
            no_clear_cache=True,
        ).create({'user': other.id})

    def test_connect_user_webhook_can_read(self):
        """Webhook user can read PBX users required for call routing."""
        self.connect_user_own.with_user(self.webhook_user).read(['name'])

    def test_connect_user_webhook_cannot_write(self):
        """Webhook user cannot modify PBX user configuration."""
        with self.assertRaises(AccessError):
            self.connect_user_own.with_user(self.webhook_user).write({
                'name': 'Not allowed',
            })

    # --- connect.message ---

    def test_message_user_cannot_unlink(self):
        """Connect user cannot delete messages."""
        msg = self.env['connect.message'].create({
            'from_number': '+15550001111',
            'to_number': '+15550002222',
            'status': 'received',
        })
        with self.assertRaises(AccessError):
            msg.with_user(self.connect_user_user).unlink()

    def test_message_admin_can_unlink(self):
        """Connect admin can delete messages."""
        msg = self.env['connect.message'].create({
            'from_number': '+15550001111',
            'to_number': '+15550002222',
            'status': 'received',
        })
        msg.with_user(self.connect_admin).unlink()

    # --- connect.recording ---

    def test_recording_user_read_only(self):
        """Connect user can read their own recordings but not create any."""
        rec = self.env['connect.recording'].with_context(
            skip_transcription=True).create({
            'duration': 30,
            'called_user': self.connect_user_user.id,
        })
        rec.with_user(self.connect_user_user).read(['duration'])
        with self.assertRaises(AccessError):
            self.env['connect.recording'].with_user(
                self.connect_user_user,
            ).with_context(skip_transcription=True).create({
                'duration': 10,
            })

    def test_recording_admin_full_access(self):
        """Connect admin has full access to recordings."""
        rec = self.env['connect.recording'].with_user(
            self.connect_admin,
        ).with_context(skip_transcription=True).create({
            'duration': 10,
        })
        rec.with_user(self.connect_admin).unlink()

    # --- connect.settings ---

    def test_settings_user_cannot_read(self):
        """Connect user has no access to the admin-only settings model."""
        settings = self.env['connect.settings'].search([])
        if settings:
            with self.assertRaises(AccessError):
                settings.with_user(self.connect_user_user).read(['debug_mode'])

    def test_settings_user_cannot_write(self):
        """Connect user cannot write settings."""
        settings = self.env['connect.settings'].search([])
        if settings:
            with self.assertRaises(AccessError):
                settings.with_user(self.connect_user_user).write(
                    {'debug_mode': True})

    # --- connect.favorite ---

    def test_favorite_user_full_access(self):
        """Connect user has full CRUD on favorites."""
        fav = self.env['connect.favorite'].with_user(
            self.connect_user_user).create({
            'phone_number': '+15559990000',
            'name': 'My Fav',
        })
        fav.with_user(self.connect_user_user).write({'name': 'Updated'})
        fav.with_user(self.connect_user_user).unlink()

    # --- partner form stat buttons ---
    # The Calls / Messages counts are computed with sudo(), so the buttons
    # would otherwise render for every internal user and only fail with an
    # AccessError once clicked. They must be filtered out of the arch.

    def _partner_form_arch(self, user):
        return self.env['res.partner'].with_user(user).get_view(
            self.env.ref('base.view_partner_form').id, 'form')['arch']

    def test_partner_form_hides_stat_buttons_from_plain_user(self):
        """A user outside the Connect groups is not served the stat buttons."""
        arch = self._partner_form_arch(self.basic_user)
        self.assertNotIn('connect_calls_count', arch)
        self.assertNotIn('connect_messages_count', arch)

    def test_partner_form_shows_stat_buttons_to_connect_user(self):
        """A Connect user still gets both stat buttons."""
        arch = self._partner_form_arch(self.connect_user_user)
        self.assertIn('connect_calls_count', arch)
        self.assertIn('connect_messages_count', arch)

    # --- res.users.connect_user ---
    # The field is computed by searching connect.user, which only the Connect
    # groups may read. It must resolve with compute_sudo, otherwise every
    # internal user outside those groups hits an AccessError just reading
    # their own record (own preferences, or any read() covering the field).

    def test_connect_user_field_readable_by_plain_user(self):
        """A user outside the Connect groups can read res.users.connect_user."""
        user = self.basic_user
        self.assertFalse(
            user.has_group('connect.group_user'),
            'basic_user must stay outside the Connect groups for this test')
        user.with_user(user).read(['name', 'connect_user'])

    def test_connect_user_field_resolves_for_connect_user(self):
        """The field still points at the caller's own connect.user record."""
        owner = self.connect_user_user
        self.assertEqual(
            owner.with_user(owner).connect_user, self.connect_user_own)

    # --- Connect app menu ---
    # The root menu gates the whole app (connect_addons does the same on its
    # connect_top_menu). Child menus stay ungated and inherit it.

    def _sees_connect_app(self, user):
        menus = self.env['ir.ui.menu'].with_user(user).load_menus(False)
        return any(
            menus.get(str(child), menus.get(child, {})).get('name') == 'Connect'
            for child in menus['root']['children'])

    def test_connect_app_hidden_from_plain_user(self):
        """An internal user outside the Connect groups gets no Connect app."""
        self.assertFalse(self._sees_connect_app(self.basic_user))

    def test_connect_app_visible_to_connect_user(self):
        self.assertTrue(self._sees_connect_app(self.connect_user_user))

    def test_connect_app_visible_to_connect_admin(self):
        self.assertTrue(self._sees_connect_app(self.connect_admin))

    def test_admin_can_save_non_secret_settings(self):
        settings = self.env['connect.settings'].with_user(self.connect_admin).search([], limit=1)
        self.assertTrue(settings)
        settings.write({'debug_mode': True})
        self.assertTrue(settings.debug_mode)

    def test_read_only_user_cannot_start_transcription(self):
        rec = self.env['connect.recording'].create({'called_user': self.connect_user_user.id})
        with self.assertRaises(AccessError):
            rec.with_user(self.connect_user_user).get_transcript()

    def test_shared_calls_and_recording_cost_fields(self):
        call = self._create_call(called_users=[(4, self.connect_user_user.id)])
        self.assertFalse(call.company_id)
        self.assertTrue(has_access(call.with_user(self.connect_user_user), 'read'))
        recording = self.env['connect.recording'].create({
            'call': call.id, 'called_user': self.connect_user_user.id,
            'price': '1.20', 'price_unit': 'USD', 'transcription_price': '0.04'})
        user = recording.with_user(self.connect_user_user)
        self.assertTrue(user.read(['duration']))
        for key in ('price', 'price_unit', 'transcription_price'):
            with self.assertRaises(AccessError):
                user.read([key])
        self.assertEqual(recording.with_user(self.connect_admin).price, '1.20')


# Installed providers can define global message rules on their own fields.
# On upgrade those rules already exist before those fields enter the registry.
@tagged('post_install', '-at_install')
class TestMessageReadAccess(ConnectTestCommon):

    def test_message_user_can_read(self):
        """Connect user can read messages."""
        user = new_test_user(
            self.env, login='ar_message_reader',
            groups='base.group_user,connect.group_user',
        )
        msg = self.env['connect.message'].create({
            'from_number': '+15550001111',
            'to_number': '+15550002222',
            'status': 'received',
        })
        self.assertEqual(msg.with_user(user).read(['body'])[0]['id'], msg.id)

    def _message(self, **vals):
        return self.env['connect.message'].create(dict({
            'from_number': '+15550001111', 'to_number': '+15550002222', 'status': 'received',
        }, **vals))

    def test_message_link_needs_access_to_the_record(self):
        """A later customer reply is posted to the linked record as superuser."""
        user = new_test_user(self.env, login='ar_message_linker', groups='base.group_user,connect.group_user')
        hidden = self.env['ir.config_parameter'].create({'key': 'connect.test_hidden', 'value': '1'})
        link = {'res_model': hidden._name, 'res_id': hidden.id}
        numbers = {'from_number': '+15550001111', 'to_number': '+15550002222'}
        messages = self.env['connect.message'].with_user(user)
        message = self._message().with_user(user)
        for bad in (link, {'res_model': 'res.partner', 'res_id': self.partner.id + 10 ** 6},
                    {'res_model': 'connect.no_such_model', 'res_id': 1}):
            with self.subTest(link=bad):
                with self.assertRaises(AccessError):
                    message.write(bad)
                with self.assertRaises(AccessError), self.env.cr.savepoint():
                    messages.create(dict(numbers, **bad))
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            messages.with_context(
                default_res_model=hidden._name, default_res_id=hidden.id).create(numbers)
        # The two halves of a link can be written one after the other.
        message.write({'res_model': hidden._name})
        with self.assertRaises(AccessError):
            message.write({'res_id': hidden.id})
        message.write({'res_model': 'res.partner', 'res_id': self.partner.id})
        self.assertEqual(message.res_id, self.partner.id)

    def test_message_keeps_an_unchanged_hidden_link(self):
        user = new_test_user(self.env, login='ar_message_keeper', groups='base.group_user,connect.group_user')
        hidden = self.env['ir.config_parameter'].create({'key': 'connect.test_kept', 'value': '1'})
        link = {'res_model': hidden._name, 'res_id': hidden.id}
        message = self._message(**link).with_user(user)
        message.write(dict(link, partner=self.partner.id))
        self.assertEqual(message.partner, self.partner)

    def test_message_handlers_may_link_any_record(self):
        hidden = self.env['ir.config_parameter'].create({'key': 'connect.test_routed', 'value': '1'})
        link = {'res_model': hidden._name, 'res_id': hidden.id}
        webhook = self.env.ref('connect.user_connect_webhook')
        self._message().with_user(webhook).write(link)
        self._message().with_user(webhook).sudo().write(link)

    def test_message_receipt_is_read_only_for_users(self):
        user = new_test_user(self.env, login='ar_message_editor', groups='base.group_user,connect.group_user')
        admin = new_test_user(self.env, login='ar_message_fixer', groups='base.group_user,connect.group_admin')
        message = self._message(body='Original')
        for vals in ({'body': 'Forged'}, {'status': 'failed'}, {'from_number': '+15550009999'},
                     {'sender_user': user.id}, {'direction': 'outgoing'}):
            with self.subTest(vals=vals), self.assertRaises(AccessError):
                message.with_user(user).write(vals)
        message.with_user(user).write({'body': 'Original', 'status': 'received', 'sender_user': False,
                                       'error_message': '', 'from_city': 'Toronto'})
        self.assertEqual(message.from_city, 'Toronto')
        message.with_user(admin).write({'body': 'Corrected'})
        self.assertEqual(message.body, 'Corrected')
        draft = self._message(status='draft').with_user(user)
        draft.write({'body': 'New text'})
        with self.assertRaises(AccessError):
            draft.write({'sender_user': user.id})
