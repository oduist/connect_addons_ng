"""HTTP helpers shared by the three supported Odoo series."""
from odoo import release

if release.version_info[0] >= 20:
    from odoo.http.stream import content_disposition as content_disposition
else:
    from odoo.http import content_disposition as content_disposition
