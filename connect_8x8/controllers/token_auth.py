# -*- coding: utf-8 -*-
"""Shared-token authentication for 8x8 -> Odoo webhook endpoints.

8x8 does not sign webhooks. Each webhook registered by Odoo carries the
eightx8_webhook_token twice: as ``?token=`` in the URL and as the static
authentication header value (``Bearer <token>``) stored with the webhook.
Either one is accepted, so a webhook pasted by hand into the 8x8 Connect
portal with a Bearer token or a Basic Auth password also works.
Fail-closed: requests are rejected when no token is configured, unless
verification is explicitly disabled (eightx8_verify_requests). ADR-170.
"""
import base64
import secrets

from odoo.http import request, Response


def check_eightx8_webhook_auth():
    """Return True when the request carries the valid webhook token."""
    settings = request.env['connect.settings'].sudo()
    if not settings.get_param('eightx8_verify_requests'):
        return True
    expected = settings.get_param('eightx8_webhook_token') or ''
    if not expected:
        return False

    candidates = []
    auth = request.httprequest.headers.get('Authorization', '')
    if auth.lower().startswith('basic '):
        try:
            decoded = base64.b64decode(auth[6:].strip()).decode('utf-8')
            candidates.append(decoded.split(':', 1)[-1])
        except ValueError:
            # Invalid base64, non-ASCII input or undecodable bytes.
            pass
    elif auth.lower().startswith('bearer '):
        candidates.append(auth[7:].strip())
    elif auth:
        # The voice webhook "httpAuthHeader" is passed as is.
        candidates.append(auth.strip())
    param_token = request.httprequest.values.get('token')
    if param_token:
        candidates.append(param_token)

    # Compare as bytes: secrets.compare_digest raises TypeError on a str
    # containing non-ASCII, which would turn an attacker-supplied non-ASCII
    # token into a 500 instead of the uniform 401 on this open endpoint.
    expected_b = expected.encode('utf-8', 'ignore')
    return any(
        secrets.compare_digest(candidate.encode('utf-8', 'ignore'), expected_b)
        for candidate in candidates
    )


def unauthorized_response():
    """Uniform 401 reply that leaks nothing about the expected token."""
    return Response('Unauthorized', status=401)
