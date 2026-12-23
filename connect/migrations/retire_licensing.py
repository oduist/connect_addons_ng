def remove_license_parameters(cr):
    # The licensing endpoint was installed as noupdate data. Remove only
    # retired Connect parameters, including overrides created by operators.
    cr.execute("""
        DELETE FROM ir_config_parameter
         WHERE key IN ('oduist_license_server', 'oduist_license.public_key',
                       'connect.instance_uid', 'connect.installation_date')
    """)
    cr.execute("""
        DELETE FROM ir_model_data
         WHERE module = 'connect' AND name = 'oduist_license_server'
           AND model = 'ir.config_parameter'
    """)
