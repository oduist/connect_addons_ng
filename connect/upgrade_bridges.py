"""Hand over installed Connect add-ons without uninstalling their records (ADR-103)."""
import logging

_logger = logging.getLogger(__name__)


def adopt(cr, old, new):
    """Run before the target loads its XML, including on first installation."""
    cr.execute("SELECT name, id, state FROM ir_module_module WHERE name IN %s",
               [(old, new)])
    modules = {name: (key, state) for name, key, state in cr.fetchall()}
    if old not in modules or modules[old][1] not in ('installed', 'to upgrade'):
        return
    old_id, new_id = modules[old][0], modules[new][0]
    # The same inherited model/field may already be registered by both
    # packages. Only identical references can safely share a single XML ID.
    cr.execute("""
        SELECT a.name FROM ir_model_data a JOIN ir_model_data b ON a.name = b.name
        WHERE a.module = %s AND b.module = %s
          AND (a.model, a.res_id) IS DISTINCT FROM (b.model, b.res_id)
        LIMIT 1
    """, (old, new))
    conflict = cr.fetchone()
    if conflict:
        raise RuntimeError(f"Cannot merge {old} into {new}: conflicting XML ID {conflict[0]}")
    cr.execute("""
        DELETE FROM ir_model_data a USING ir_model_data b
        WHERE a.module = %s AND b.module = %s AND a.name = b.name
          AND a.model = b.model AND a.res_id = b.res_id
    """, (old, new))
    cr.execute("UPDATE ir_model_data SET module = %s WHERE module = %s", (new, old))
    cr.execute("""
        UPDATE ir_ui_view SET key = %s || substr(key, %s)
        WHERE left(key, %s) = %s
    """, (new, len(old) + 1, len(old) + 1, old + '.'))
    cr.execute("UPDATE ir_model_constraint SET module = %s WHERE module = %s", (new_id, old_id))
    cr.execute("UPDATE ir_model_relation SET module = %s WHERE module = %s", (new_id, old_id))


def retire(cr, old, new):
    """Only retire empty compatibility packages after the dependency graph loads."""
    cr.execute("SELECT state FROM ir_module_module WHERE name = %s", (new,))
    if cr.fetchone() != ('installed',):
        raise RuntimeError(f"Upgrade {new} before retiring {old}")
    cr.execute("""
        SELECT 1 FROM ir_module_module m WHERE m.name = %s AND (
            EXISTS (SELECT FROM ir_model_data WHERE module = m.name)
            OR EXISTS (SELECT FROM ir_model_constraint WHERE module = m.id)
            OR EXISTS (SELECT FROM ir_model_relation WHERE module = m.id))
    """, (old,))
    if cr.fetchone():
        raise RuntimeError(f"{old} still owns records. Upgrade {new} with {old}.")
    cr.execute("""
        SELECT m.name FROM ir_module_module_dependency d
        JOIN ir_module_module m ON m.id = d.module_id
        WHERE d.name = %s AND m.state IN ('installed', 'to install', 'to upgrade')
    """, (old,))
    if consumers := cr.fetchall():
        _logger.info("Keeping %s for installed dependents: %s", old, consumers)
        return
    cr.execute("""
        UPDATE ir_module_module SET state = 'uninstalled', latest_version = NULL
        WHERE name = %s AND state = 'installed'
    """, (old,))
