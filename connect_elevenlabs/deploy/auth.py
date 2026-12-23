"""Verify the current ElevenLabs upstream signature before the WebSocket upgrade."""
import json
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlsplit

import jwt
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.mldsa import MLDSA44PublicKey

ALGORITHM = 'ML-DSA-44'
HEADER = 'X-ElevenLabs-Speech-Engine-Signature'
LEEWAY = 60


class UpstreamVerifier(jwt.algorithms.Algorithm):
    """PyJWT adapter for cryptography's verify-only ML-DSA public keys."""

    def prepare_key(self, key):
        if not isinstance(key, MLDSA44PublicKey):
            raise ValueError('Expected an ML-DSA-44 public key.')
        return key

    def verify(self, msg, key, sig):
        try:
            key.verify(sig, msg)
            return True
        except InvalidSignature:
            return False

    def sign(self, msg, key):
        raise NotImplementedError

    def to_jwk(self, key, as_dict=False):
        raise NotImplementedError

    def from_jwk(self, jwk):
        if (jwk.get('kty') != 'AKP' or jwk.get('alg') != ALGORITHM or jwk.get('use') != 'sig'):
            raise ValueError('Unexpected public key type.')
        return MLDSA44PublicKey.from_public_bytes(jwt.utils.base64url_decode(jwk['pub']))


jwt.register_algorithm(ALGORITHM, UpstreamVerifier())


class Access:
    def __init__(self, path, workspace, engine, audience, cache):
        self.path = Path(path)
        self.workspace = workspace
        self.engine = engine
        self.audience = audience
        url = urlsplit(audience)
        if (not workspace or not engine or url.scheme != 'wss' or not url.hostname or url.username
                or url.fragment or url.query or not url.path):
            raise ValueError('Set a workspace ID, engine ID and the external WSS URL with a path.')
        self.route = url.path
        self.keys = {}
        self.modified = None
        self.refresh()
        self.db = sqlite3.connect(cache, timeout=1)
        self.db.execute('CREATE TABLE IF NOT EXISTS used (id TEXT PRIMARY KEY, expires INTEGER NOT NULL)')
        self.db.execute('CREATE INDEX IF NOT EXISTS used_expiry ON used(expires)')

    def refresh(self):
        stamp = self.path.stat().st_mtime_ns
        if stamp == self.modified:
            return
        data = json.loads(self.path.read_text())
        if data['speech_engine_id'] != self.engine or data['speech_engine']['ws_url'] != self.audience:
            raise ValueError('Unexpected engine configuration.')
        auth = data['upstream_auth']
        issuer = auth['issuer']
        if not issuer.startswith('https://') or not issuer.endswith('/workspaces/' + self.workspace):
            raise ValueError('Workspace issuer mismatch.')
        keys = {item['kid']: UpstreamVerifier().from_jwk(item) for item in auth['keys']}
        if not keys or len(keys) != len(auth['keys']):
            raise ValueError('Missing or ambiguous signing keys.')
        self.keys, self.issuer, self.modified = keys, issuer, stamp

    def check(self, header):
        self.refresh()
        prefix, token = header.split(' ', 1)
        if prefix.lower() != 'bearer' or not token or len(token) > 16000:
            raise ValueError('Missing signature.')
        info = jwt.get_unverified_header(token)
        if info.get('alg') != ALGORITHM or info.get('crit') or info.get('b64', True) is not True:
            raise ValueError('Unexpected signature scheme.')
        claims = jwt.decode(
            token, self.keys[info['kid']], algorithms=[ALGORITHM],
            issuer=self.issuer, subject=self.engine, audience=self.audience, leeway=LEEWAY,
            options={'require': ['iss', 'sub', 'aud', 'exp', 'jti', 'speech_engine_id', 'workspace_id']},
        )
        if (claims['speech_engine_id'] != self.engine or claims['workspace_id'] != self.workspace
                or not claims['jti'] or not isinstance(claims['exp'], int)):
            raise ValueError('Unexpected upstream identity.')
        with self.db:
            self.db.execute('DELETE FROM used WHERE expires <= ?', (int(time.time()),))
            self.db.execute('INSERT INTO used VALUES (?, ?)', (claims['jti'], claims['exp'] + LEEWAY))

    def before_upgrade(self, connection, request):
        if request.path != self.route:
            return connection.respond(404, 'Not found')
        try:
            self.check(request.headers[HEADER])
        except Exception:
            return connection.respond(401, 'Invalid upstream identity')
        return None
