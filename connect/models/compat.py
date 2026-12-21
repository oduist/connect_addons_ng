from odoo import release


def invalidate_records(records, fields=None):
    if release.version_info[0] >= 16:
        records.invalidate_recordset(fields)
    else:
        records.invalidate_cache(fields, records.ids)
