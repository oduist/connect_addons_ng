"""Adopt the numbering plan archived by connect's ADR-031 migration."""

from psycopg2 import sql


def columns(cr, table):
    cr.execute("""
        SELECT column_name FROM information_schema.columns
        WHERE table_schema = current_schema() AND table_name = %s
    """, (table,))
    return {row[0] for row in cr.fetchall()}


def migrate(cr, version):
    for name in ('exten', 'outgoing_callerid', 'callflow', 'callflow_choice',
                 'number', 'message_configuration', 'user_callflow', 'user_callflow_call'):
        source = f'_connect_{name}_legacy'
        target = f'connect_vonage_{name}'
        shared = columns(cr, source) & columns(cr, target)
        if not shared:
            continue
        fields = sql.SQL(', ').join(map(sql.Identifier, sorted(shared)))
        cr.execute(sql.SQL('INSERT INTO {} ({}) SELECT {} FROM {}').format(
            sql.Identifier(target), fields, fields, sql.Identifier(source)))
        cr.execute(sql.SQL("""
            SELECT setval(pg_get_serial_sequence(%s, 'id'),
                          COALESCE(MAX(id), 1), MAX(id) IS NOT NULL) FROM {}
        """).format(sql.Identifier(target)), (target,))

    cr.execute("""
        UPDATE connect_vonage_exten SET model = 'connect.vonage.callflow'
        WHERE model = 'connect.callflow'
    """)
    cr.execute("""
        UPDATE connect_vonage_user_callflow SET method = 'vonage_' || method
        WHERE method IN ('render_client', 'render_voicemail')
    """)
    # Steps of another provider, such as SIP phones, have no Vonage renderer.
    cr.execute("""
        DELETE FROM connect_vonage_user_callflow
        WHERE method NOT IN ('vonage_render_client', 'vonage_render_voicemail')
    """)
    if columns(cr, '_connect_callflow_connect_user_rel_legacy'):
        cr.execute("""
            INSERT INTO connect_user_connect_vonage_callflow_rel
                (connect_vonage_callflow_id, connect_user_id)
            SELECT connect_callflow_id, connect_user_id
            FROM _connect_callflow_connect_user_rel_legacy
        """)
    available = columns(cr, 'connect_user')
    for name in ('exten', 'outgoing_callerid', 'username', 'client_enabled', 'client_ring_timeout'):
        if name in available:
            cr.execute(sql.SQL('UPDATE connect_user SET {} = {} WHERE {} IS NOT NULL').format(
                sql.Identifier('vonage_' + name), sql.Identifier(name), sql.Identifier(name)))
    cr.execute("""
        UPDATE connect_user AS u SET vonage_exten_number = e.number
        FROM connect_vonage_exten AS e WHERE e.id = u.vonage_exten
    """)
    if 'legacy_exten' in columns(cr, 'connect_ncco'):
        cr.execute('UPDATE connect_ncco SET exten = legacy_exten')
        cr.execute('ALTER TABLE connect_ncco DROP COLUMN legacy_exten')
