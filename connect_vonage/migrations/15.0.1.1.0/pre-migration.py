"""Keep NCCO links until the new Vonage extensions have been populated."""


def migrate(cr, version):
    cr.execute("SELECT to_regclass('_connect_exten_legacy')")
    if cr.fetchone()[0]:
        cr.execute('ALTER TABLE connect_ncco RENAME COLUMN exten TO legacy_exten')
    # Standalone Vonage used to require a shared username for every PBX
    # user. Twilio also makes this column optional in the current registry.
    cr.execute("""
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'connect_user' AND column_name = 'username'
    """)
    if cr.fetchone():
        cr.execute('ALTER TABLE connect_user ALTER COLUMN username DROP NOT NULL')
