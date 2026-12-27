def migrate(cr, version):
    # A direct upgrade of just the empty package would drop its original data.
    cr.execute("SELECT 1 FROM ir_model_data WHERE module = 'connect_elevenlabs_knowledge' LIMIT 1")
    if cr.fetchone():
        raise RuntimeError("Upgrade connect_elevenlabs first to transfer knowledge documents.")
