from unittest.mock import patch

from psycopg2.errors import SerializationFailure

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user

from .common import ConnectProjectTestCommon


class TestLookup(ConnectProjectTestCommon):

    def test_incoming_call_links_open_task(self):
        """Drive the real connect.call.process_call_event() hook end-to-end
        (first-leg channel -> call creation) and assert the Project bridge's
        task-by-partner auto-link runs as a side effect, rather than faking
        the link by hand."""
        project = self.Project.sudo().create({
            'name': 'Support Project', 'partner_id': self.partner.id,
        })
        open_stage = self.env['project.task.type'].sudo().create({
            'name': 'Open', 'fold': False, 'project_ids': [(4, project.id)],
        })
        task = self.Task.sudo().create({
            'name': 'Support ticket', 'partner_id': self.partner.id,
            'project_id': project.id, 'stage_id': open_stage.id,
        })
        self.env.flush_all()
        # Set the channel's partner directly: connect core's number-matching
        # (_find_partner) is exercised by the core module's own tests, not
        # here — we only need call.partner populated so the Project bridge's
        # task-by-partner lookup has something to act on.
        channel = self._create_channel(
            'project-pce1', caller=self.partner.phone, called='+380670000001',
            partner=self.partner.id,
        )
        channel.status = 'completed'
        with self.mock_connect_reload_view(), \
                patch.object(type(self.Call), 'register_call_post_message') as post:
            call_id = self.Call.process_call_event(channel)
        self.assertTrue(call_id)
        self.assertEqual(channel.call.partner, self.partner)
        self.assertEqual(channel.call.task, task)
        self.assertIn(task, [args[0] for args, _ in post.call_args_list])
        self.assertFalse(channel.call.project)

    def test_incoming_call_links_project_when_no_open_task(self):
        """When the partner has no open (non-folded stage) task, fall back
        to a project match."""
        project = self.Project.sudo().create({
            'name': 'Support Project', 'partner_id': self.partner.id,
        })
        folded_stage = self.env['project.task.type'].sudo().create({
            'name': 'Done', 'fold': True, 'project_ids': [(4, project.id)],
        })
        self.Task.sudo().create({
            'name': 'Closed ticket', 'partner_id': self.partner.id,
            'project_id': project.id, 'stage_id': folded_stage.id,
        })
        self.env.flush_all()
        channel = self._create_channel(
            'project-pce2', caller=self.partner.phone, called='+380670000001',
            partner=self.partner.id,
        )
        with self.mock_connect_reload_view():
            call_id = self.Call.process_call_event(channel)
        self.assertTrue(call_id)
        self.assertEqual(channel.call.partner, self.partner)
        self.assertFalse(channel.call.task)
        self.assertEqual(channel.call.project, project)

    def test_get_ref_reflects_task(self):
        task = self.Task.sudo().create({'name': 'T', 'partner_id': self.partner.id})
        call = self._create_call()
        call.task = task
        self.assertEqual(call.ref, task)

    def test_get_ref_reflects_project_when_no_task(self):
        project = self.Project.sudo().create({'name': 'P', 'partner_id': self.partner.id})
        call = self._create_call()
        call.project = project
        self.assertEqual(call.ref, project)

    def test_create_with_connect_call_id_backlinks_call(self):
        call = self._create_call()
        task = self.Task.with_context(connect_task_call_id=call.id).create({
            'name': 'T', 'partner_id': self.partner.id,
        })
        self.env.flush_all()
        self.assertEqual(call.task, task)

    def _open_task(self, **vals):
        project = self.Project.create({'name': 'Support', 'partner_id': self.partner.id})
        stage = self.env['project.task.type'].create({
            'name': 'Open', 'fold': False, 'project_ids': [(4, project.id)]})
        return self.Task.create({
            'name': 'Ticket', 'partner_id': self.partner.id,
            'project_id': project.id, 'stage_id': stage.id, **vals})

    def test_closed_task_and_templates_are_skipped(self):
        task = self._open_task()
        for vals in ({'state': '1_done'}, {'state': '1_canceled'},
                     {'state': '01_in_progress', 'is_template': True}):
            with self.subTest(vals=vals):
                task.write(vals)
                call = self._create_call(partner=self.partner.id)
                call._match_call_records()
                self.assertFalse(call.task)
                self.assertEqual(call.project, task.project_id)
        task.write({'is_template': False})
        task.project_id.is_template = True
        call = self._create_call(partner=self.partner.id)
        call._match_call_records()
        self.assertFalse(call.task or call.project)

    def test_open_task_without_stage(self):
        project = self.Project.create({'name': 'No stages', 'partner_id': self.partner.id})
        task = self.Task.create({
            'name': 'Ticket', 'partner_id': self.partner.id,
            'project_id': project.id, 'stage_id': False})
        self.assertFalse(task.stage_id)
        private = self.Task.create({'name': 'Private', 'partner_id': self.partner.id})
        self.assertFalse(private.project_id or private.stage_id)
        call = self._create_call(partner=self.partner.id)
        call._match_call_records()
        self.assertEqual(call.task, task)

    def test_unavailable_call_does_not_block_task(self):
        user = new_test_user(
            self.env, login='project_other_agent', groups='project.group_project_user,connect.group_user')
        hidden = self._create_call()
        deleted = self._create_call()
        deleted_id = deleted.id
        deleted.unlink()
        for call_id in (hidden.id, deleted_id):
            with self.subTest(call_id=call_id):
                self.assertTrue(self.Task.with_user(user).with_context(connect_task_call_id=call_id).create({
                    'name': 'Callback'}))
        self.assertFalse(hidden.task)

    def test_call_fields_need_connect_access(self):
        """read() without a field list fetches every field the user may access."""
        names = {'connect_calls', 'connect_calls_count', 'recorded_calls'}
        for login, groups, expected in (
                ('project_reader', 'project.group_project_user', set()),
                ('project_agent', 'project.group_project_user,connect.group_user', names)):
            user = new_test_user(self.env, login=login, groups=groups)
            for model in (self.Task, self.Project):
                with self.subTest(login=login, model=model._name):
                    self.assertEqual(names & model.with_user(user).fields_get().keys(), expected)

    def test_task_button_needs_project_access(self):
        view = self.env.ref('connect.view_connect_call_form')
        for login, groups, visible in (
                ('connect_only', 'base.group_user,connect.group_user', False),
                ('connect_project', 'project.group_project_user,connect.group_user', True)):
            with self.subTest(login=login):
                user = new_test_user(self.env, login=login, groups=groups)
                arch = self.Call.with_user(user).get_view(view.id, 'form')['arch']
                self.assertEqual('create_task_button' in arch, visible)

    def test_unlink_survives_later_events(self):
        task = self._open_task()
        call = self._create_call(partner=self.partner.id)
        call._match_call_records()
        self.assertEqual(call.task, task)
        call.unlink_task()
        call._match_call_records()
        self.assertFalse(call.task or call.project)
        call.task = task
        call.task = False
        call._match_call_records()
        self.assertFalse(call.task or call.project)

    def test_routed_call_uses_its_company(self):
        office = self.env['res.company'].create({'name': 'Office'})
        project = self.Project.create({
            'name': 'Office job', 'partner_id': self.partner.id, 'company_id': office.id})
        foreign = self.Project.create({
            'name': 'Main job', 'partner_id': self.partner.id,
            'company_id': self.env.company.id})
        call = self._create_call(partner=self.partner.id, routing_company_id=office.id)
        call._match_call_records()
        self.assertEqual(call.project, project)
        with self.assertRaises(ValidationError):
            call.project = foreign
            self.env.flush_all()

    def test_serialization_failure_is_retried(self):
        call = self._create_call(partner=self.partner.id)
        with patch.object(type(call), '_match_project_records', autospec=True,
                          side_effect=SerializationFailure()):
            with self.assertRaises(SerializationFailure):
                call._match_call_records()

    def test_subtask_does_not_take_the_call_link(self):
        call = self._create_call()
        project = self.Project.create({'name': 'Support'})
        task = self.Task.with_context(connect_task_call_id=call.id).create({
            'name': 'Main', 'project_id': project.id,
            'child_ids': [(0, 0, {'name': 'Sub', 'project_id': project.id})]})
        self.assertTrue(task.child_ids)
        self.assertEqual(call.task, task)

    def test_new_task_is_named_after_the_external_party(self):
        for direction, name in (('incoming', 'Call from +380671111111'),
                                ('outgoing', 'Call to +380670000001')):
            with self.subTest(direction=direction):
                call = self._create_call(direction=direction)
                self.assertEqual(call.create_task_button()['context']['default_name'], name)
        call = self._create_call(caller=False)
        self.assertEqual(call.create_task_button()['context']['default_name'], 'Call from Unknown number')

    def test_only_the_task_button_links_a_new_task(self):
        """A quotation started from a call carries connect_call_id when it is
        confirmed. Its generated service tasks must not take the call."""
        project = self.Project.create({'name': 'Support'})
        call = self._create_call(partner=self.partner.id, project=project.id)
        self.Task.with_context(connect_call_id=call.id).create({
            'name': 'Service', 'project_id': project.id})
        self.assertFalse(call.task)
        self.assertEqual(call.project, project)
        context = call.create_task_button()['context']
        task = self.Task.with_context(**context).create({'project_id': project.id})
        self.assertEqual(call.task, task)

    def test_linked_task_opens_without_the_call_context(self):
        """A contact created from that form must not replace the caller."""
        task = self._open_task()
        call = self._create_call(partner=self.partner.id, task=task.id)
        action = call.create_task_button()
        self.assertEqual(action['res_id'], task.id)
        self.assertNotIn('connect_call_id', action['context'])
        self.assertNotIn('connect_task_call_id', action['context'])

    def test_summary_edit_with_restricted_task(self):
        self.Settings.set_param('register_summary', True)
        task = self._open_task()
        task.project_id.privacy_visibility = 'followers'
        user = new_test_user(self.env, login='project_call_user', groups='base.group_user,connect.group_user')
        self.assertFalse(task.with_user(user).has_access('read'))
        call = self._create_call(task=task.id, caller_user=user.id)
        with patch.object(type(call), 'register_summary_to_rec', autospec=True) as post, \
                self.mock_connect_reload_view():
            call.with_user(user).summary = '<p>Follow up</p>'
            self.env.flush_all()
        self.assertIn(task, [args[1] for args, _ in post.call_args_list])

    def test_recordings_page_needs_connect_access(self):
        views = ('project.view_task_form2', 'project.edit_project')
        for login, groups, visible in (
                ('project_only', 'project.group_project_user', False),
                ('project_connect', 'project.group_project_user,connect.group_user', True)):
            user = new_test_user(self.env, login=login, groups=groups)
            for xmlid in views:
                with self.subTest(login=login, view=xmlid):
                    view = self.env.ref(xmlid)
                    arch = self.env[view.model].with_user(user).get_view(view.id, 'form')['arch']
                    self.assertEqual('name="recorded_calls"' in arch, visible)

    def test_contact_number_edit_without_contact_rights(self):
        task = self._open_task()
        user = new_test_user(self.env, login='project_phone', groups='project.group_project_user')
        self.assertFalse(self.partner.with_user(user).has_access('write'))
        task.with_user(user).partner_phone = '+380672222222'
        self.env.flush_all()
        self.assertEqual(self.partner.phone, '+380672222222')

    def test_origin_record_wins_over_partner_match(self):
        origin = self._open_task()
        newer = self._open_task()
        for record, field in ((origin, 'task'), (origin.project_id, 'project')):
            # A call to a number without a contact links to its origin as well.
            for partner in (self.partner.id, False):
                with self.subTest(field=field, partner=partner):
                    call = self._create_call(
                        partner=partner, direction='outgoing',
                        origin_model=record._name, origin_res_id=record.id)
                    call._match_call_records()
                    self.assertEqual(call[field], record)
                    self.assertFalse(call['project' if field == 'task' else 'task'])
                    call.unlink_task()
                    call._match_call_records()
                    self.assertFalse(call.task or call.project)
        call = self._create_call(partner=self.partner.id)
        call._match_call_records()
        self.assertEqual(call.task, newer)

    def test_private_or_foreign_origin_is_not_linked(self):
        office = self.env['res.company'].create({'name': 'Office'})
        private = self.Task.create({'name': 'Private'})
        foreign = self.Project.create({'name': 'Main job', 'company_id': self.env.company.id})
        for record, company in ((private, False), (foreign, office.id)):
            with self.subTest(record=record):
                call = self._create_call(
                    direction='outgoing', routing_company_id=company,
                    origin_model=record._name, origin_res_id=record.id)
                call._match_call_records()
                self.assertFalse(call.task or call.project)

    def _restricted_task(self):
        task = self._open_task()
        task.project_id.privacy_visibility = 'followers'
        return task

    def test_unreadable_record_cannot_be_linked(self):
        task = self._restricted_task()
        agent = new_test_user(self.env, login='project_link_agent', groups='base.group_user,connect.group_user')
        call = self._create_call(answered_user=agent.id)
        calls = self.Call.with_user(agent)
        for name, record in (('task', task), ('project', task.project_id)):
            with self.subTest(name=name):
                with self.assertRaises(AccessError), self.env.cr.savepoint():
                    calls.browse(call.id).write({name: record.id})
                with self.assertRaises(AccessError), self.env.cr.savepoint():
                    calls.create({'answered_user': agent.id, name: record.id})
                with self.assertRaises(AccessError), self.env.cr.savepoint():
                    calls.with_context(**{'default_%s' % name: record.id}).create({'answered_user': agent.id})
        call.invalidate_recordset()
        self.assertFalse(call.task or call.project)
        readable = self._open_task()
        calls.browse(call.id).task = readable.id
        self.assertEqual(call.task, readable)

    def test_agent_task_from_call_is_linked(self):
        agent = new_test_user(
            self.env, login='project_button_agent', groups='project.group_project_user,connect.group_user')
        followed = self.Project.create({'name': 'Followed', 'privacy_visibility': 'followers'})
        followed.message_subscribe(partner_ids=agent.partner_id.ids)
        # Without a project the task is private to the agent.
        for project in (followed, self.Project):
            with self.subTest(project=project):
                call = self._create_call(answered_user=agent.id, partner=self.partner.id)
                context = call.with_user(agent).create_task_button()['context']
                task = self.Task.with_user(agent).with_context(**context).create({'project_id': project.id})
                self.assertEqual(call.task, task)

    def test_unreadable_record_can_be_unlinked(self):
        task = self._restricted_task()
        agent = new_test_user(self.env, login='project_unlink_agent', groups='base.group_user,connect.group_user')
        for name, record in (('task', task), ('project', task.project_id)):
            with self.subTest(name=name):
                call = self._create_call(answered_user=agent.id, **{name: record.id})
                # Run the pending tracking of the fixtures. It would cache the record.
                self.env.cr.flush()
                self.env.invalidate_all()
                # The fixture call disables tracking, so take the call without its context.
                self.Call.with_user(agent).browse(call.id).unlink_task()
                self.env.cr.flush()
                self.assertFalse(call[name])
                tracking = self.env['mail.tracking.value'].sudo().search([
                    ('mail_message_id.model', '=', 'connect.call'), ('mail_message_id.res_id', '=', call.id)])
                self.assertEqual(tracking.mapped('old_value_char'), [record.display_name])
