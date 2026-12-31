"""Short-lived signed JWT tokens for Control Plane <-> AI Engine communication."""

from __future__ import annotations

import time
from dataclasses import dataclass

import jwt

INTERNAL_AUDIENCE = "ai-engine"
INTERNAL_ISSUER = "agentforge-api"
ALGORITHM = "HS256"


class InternalTokenError(ValueError):
    """Raised when an internal service token is missing, malformed, or invalid."""


@dataclass(frozen=True)
class InternalTokenClaims:
    subject: str
    issuer: str
    audience: str
    tenant_id: str | None
    user_id: str | None
    run_id: str | None
    scopes: tuple[str, ...]
    exp: int


def mint_internal_token(
    secret: str,
    *,
    subject: str = "agentforge-api",
    audience: str = INTERNAL_AUDIENCE,
    issuer: str = INTERNAL_ISSUER,
    ttl_seconds: int = 60,
    tenant_id: str | None = None,
    user_id: str | None = None,
    run_id: str | None = None,
    scopes: list[str] | tuple[str, ...] = ("health:read",),
) -> str:
    if not secret:
        raise InternalTokenError("INTERNAL_SERVICE_SECRET is not configured.")
    now = int(time.time())
    bounded_ttl = max(10, min(int(ttl_seconds), 300))
    payload = {
        "sub": subject,
        "iss": issuer,
        "aud": audience,
        "iat": now,
        "exp": now + bounded_ttl,
        "scopes": list(scopes),
    }
    if tenant_id:
        payload["tenant_id"] = tenant_id
    if user_id:
        payload["user_id"] = user_id
    if run_id:
        payload["run_id"] = run_id
    return jwt.encode(payload, secret, algorithm=ALGORITHM)


def verify_internal_token(
    token: str,
    secret: str,
    *,
    expected_audience: str = INTERNAL_AUDIENCE,
    expected_issuer: str = INTERNAL_ISSUER,
) -> InternalTokenClaims:
    if not secret:
        raise InternalTokenError("INTERNAL_SERVICE_SECRET is not configured.")
    if not token:
        raise InternalTokenError("Missing internal service token.")
    try:
        decoded = jwt.decode(
            token,
            secret,
            algorithms=[ALGORITHM],
            audience=expected_audience,
            issuer=expected_issuer,
            options={"require": ["sub", "iss", "aud", "exp", "iat"]},
        )
    except jwt.PyJWTError as exc:
        raise InternalTokenError(f"Invalid internal service token: {exc}") from exc

    raw_scopes = decoded.get("scopes") or []
    scopes = tuple(str(item) for item in raw_scopes) if isinstance(raw_scopes, list) else ()
    return InternalTokenClaims(
        subject=str(decoded["sub"]),
        issuer=str(decoded["iss"]),
        audience=str(decoded["aud"]),
        tenant_id=str(decoded["tenant_id"]) if decoded.get("tenant_id") else None,
        user_id=str(decoded["user_id"]) if decoded.get("user_id") else None,
        run_id=str(decoded["run_id"]) if decoded.get("run_id") else None,
        scopes=scopes,
        exp=int(decoded["exp"]),
    )
