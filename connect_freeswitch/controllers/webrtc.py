# -*- coding: utf-8 -*-
import logging
from odoo import http, release
from odoo.http import request

_logger = logging.getLogger(__name__)

# Odoo 19 introduced the 'jsonrpc' route type; on 18.0 the equivalent is 'json'.
_JSON_ROUTE = 'jsonrpc' if release.version_info[0] >= 19 else 'json'


class WebRTCController(http.Controller):
    """Controller for WebRTC/Verto client configuration."""

    @http.route('/connect/webrtc/config', type=_JSON_ROUTE, auth='user', methods=['POST'])
    def get_webrtc_config(self):
        """
        Get WebRTC configuration for the current user.
        Returns credentials and FreeSWITCH socket URL if user has
        a connect.user record with WebRTC enabled.
        """
        # Delegate to the method used by the web phone so both paths rotate the
        # password (ADR-141) and return the same payload.
        return request.env['connect.settings'].get_webrtc_config()
