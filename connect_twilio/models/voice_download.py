"""Read bounded provider files without passing Twilio API credentials."""

import re
import time
from urllib.parse import parse_qs, urlsplit

import requests

from odoo.exceptions import UserError


def voice_download(url, limit):
    try:
        parts = urlsplit(url or '')
        if parts.scheme != 'https' or parts.fragment or not parts.path or len(url) > 16384:
            raise ValueError()
        if not re.fullmatch(r'(?:[a-z0-9-]+\.)+twilio\.com', parts.netloc):
            query = parse_qs(parts.query, max_num_fields=40)
            if (not re.fullmatch(r'(?:[a-z0-9.-]+\.)?s3(?:[.-][a-z0-9-]+)?\.amazonaws\.com', parts.netloc)
                    or not (query.get('X-Amz-Signature') or query.get('Signature'))):
                raise ValueError()
        data = bytearray()
        deadline = time.monotonic() + 30
        with requests.Session() as session:
            session.trust_env = False
            with session.get(url, timeout=(5, 12), allow_redirects=False, stream=True) as reply:
                if reply.status_code != 200:
                    raise ValueError()
                for part in reply.iter_content(chunk_size=65536):
                    if len(data) + len(part) > limit or time.monotonic() >= deadline:
                        raise ValueError()
                    data.extend(part)
        if not data:
            raise ValueError()
        return bytes(data)
    except (TypeError, ValueError, requests.RequestException):
        raise UserError('The provider file is unavailable, expired or too large.') from None
