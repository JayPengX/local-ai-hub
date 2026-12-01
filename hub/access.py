"""Optional second check of Cloudflare Access on requests that arrive through the tunnel.

Cloudflare Access already blocks anyone who is not on the allow-list at the edge.
When ``tunnel.access.team_domain`` and ``audiences`` are configured, the dashboard
also verifies the signed ``Cf-Access-Jwt-Assertion`` header, so a misconfigured
Access policy cannot silently expose the hub's start/stop buttons.
"""

from __future__ import annotations

import logging
import time

import httpx

from .config import AccessSettings

log = logging.getLogger("hub.access")


class AccessVerifier:
    def __init__(self, settings: AccessSettings) -> None:
        self.s = settings
        self._keys: dict = {}
        self._fetched = 0.0

    @property
    def enabled(self) -> bool:
        return bool(self.s.team_domain and self.s.audiences)

    def _jwks(self) -> dict:
        if time.time() - self._fetched > 3600 or not self._keys:
            url = f"https://{self.s.team_domain}/cdn-cgi/access/certs"
            self._keys = httpx.get(url, timeout=10).json()
            self._fetched = time.time()
        return self._keys

    def verify(self, token: str | None) -> dict | None:
        """Return the JWT claims if valid, else None."""
        if not token:
            return None
        try:
            import jwt  # PyJWT
        except ImportError:
            log.error("PyJWT is not installed; cannot verify Cloudflare Access tokens")
            return None
        try:
            header = jwt.get_unverified_header(token)
            keys = {k["kid"]: k for k in self._jwks().get("keys", [])}
            jwk = keys.get(header.get("kid"))
            if jwk is None:
                self._fetched = 0  # key rotation: refetch next time
                return None
            key = jwt.algorithms.RSAAlgorithm.from_jwk(jwk)
            return jwt.decode(token, key=key, algorithms=["RS256"], audience=self.s.audiences,
                              issuer=f"https://{self.s.team_domain}")
        except Exception as exc:
            log.warning("rejected Access token: %s", exc)
            return None


def came_through_tunnel(headers) -> bool:
    return "cf-connecting-ip" in headers or "cf-ray" in headers
