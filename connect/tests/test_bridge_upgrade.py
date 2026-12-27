from odoo.tests import TransactionCase

from odoo.addons.connect.upgrade_bridges import adopt, retire


class TestBridgeUpgrade(TransactionCase):
    def setUp(self):
        super().setUp()
        self.old = 'trial_old_bridge'
        self.new = 'trial_new_bridge'
        self.env.cr.execute("""
            INSERT INTO ir_module_module (name, state)
            VALUES (%s, 'installed'), (%s, 'installed')
        """, (self.old, self.new))
        self.alias(self.old, self.env.user.id)

    def alias(self, module, res_id):
        self.env.cr.execute("""
            INSERT INTO ir_model_data (module, name, model, res_id, noupdate)
            VALUES (%s, 'example', 'res.users', %s, TRUE)
        """, (module, res_id))

    def test_move_id_and_retire_once(self):
        with self.assertRaises(RuntimeError):
            retire(self.env.cr, self.old, self.new)
        adopt(self.env.cr, self.old, self.new)
        adopt(self.env.cr, self.old, self.new)
        retire(self.env.cr, self.old, self.new)
        self.env.cr.execute("SELECT state FROM ir_module_module WHERE name = %s", (self.old,))
        self.assertEqual(self.env.cr.fetchone(), ('uninstalled',))
        self.env.cr.execute("SELECT res_id, noupdate FROM ir_model_data WHERE module = %s", (self.new,))
        self.assertEqual(self.env.cr.fetchall(), [(self.env.user.id, True)])

    def test_shared_id_and_external_consumer(self):
        self.alias(self.new, self.env.user.id)
        self.env.cr.execute("""
            INSERT INTO ir_module_module_dependency (name, module_id)
            SELECT %s, id FROM ir_module_module WHERE name = %s
        """, (self.old, self.new))
        adopt(self.env.cr, self.old, self.new)
        retire(self.env.cr, self.old, self.new)
        self.env.cr.execute("SELECT state FROM ir_module_module WHERE name = %s", (self.old,))
        self.assertEqual(self.env.cr.fetchone(), ('installed',))

    def test_conflicting_target_refused(self):
        self.alias(self.new, self.env.user.id + 1)
        with self.assertRaisesRegex(RuntimeError, 'conflicting XML ID'):
            adopt(self.env.cr, self.old, self.new)
        self.env.cr.execute("SELECT COUNT(*) FROM ir_model_data WHERE module = %s", (self.old,))
        self.assertEqual(self.env.cr.fetchone()[0], 1)
