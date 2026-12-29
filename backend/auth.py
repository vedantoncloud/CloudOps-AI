"""Small bearer-token boundary for the assembled API application.

Tokens are supplied by the deployment environment; this module does not issue
or persist credentials. Use an upstream identity provider for token lifecycle.
"""

import json
import os
import re
import math
import time
from dataclasses import dataclass

from fastapi import HTTPException, Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse
from services.aws_service import reset_aws_tenant, set_aws_tenant


@dataclass(frozen=True)
class Principal:
    subject: str
    role: str
    tenant_id: str
    expires_at: float | None = None


ROLE_LEVEL = {"reader": 1, "operator": 2, "admin": 3, "platform_admin": 4}
# RFC 6750 b64token syntax: visible ASCII token characters, with optional trailing padding.
_BEARER_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9._~+/-]+=*\Z")
PUBLIC_PATHS = {
    "/", "/health", "/ready",
    # The console shell contains no tenant data; its API requests remain protected.
    "/console", "/static/console.css", "/static/console.js",
    "/demo", "/static/demo.css", "/static/demo.js",
}
# These endpoints expose shared, cross-tenant audit state and require an
# explicitly configured platform administrator. Tenant admins remain scoped.
# Approval decisions remain operator-level POST operations.
PLATFORM_ADMIN_ONLY_PATHS = {
    "/autonomy/audit/health",
    "/autonomy/audit/pending",
    "/autonomy/audit/reconciliation",
    "/autonomy/audit/integrity",
    "/autonomy/audit/chain/export",
    "/autonomy/audit/database/backup",
    "/operations/recovery",
}

ADMIN_ONLY_PATHS = {
    "/metrics",
    "/cloud/aws/account-costs",
    "/operations/failures",
    "/operations/aws-failures",
    "/operations/database-failures",
    # This summary is tenant-scoped but remains administrator-only.
    "/autonomy/control-plane/summary",
}


def _matches_protected_path(path: str, protected_paths: set[str]) -> bool:
    """Match a protected endpoint and its subroutes independent of slash form."""
    normalized = path.rstrip("/") or "/"
    return any(
        normalized == protected.rstrip("/")
        or normalized.startswith(protected.rstrip("/") + "/")
        for protected in protected_paths
    )


def is_platform_admin_only_path(path: str) -> bool:
    """Return whether an endpoint exposes shared platform audit state."""
    return _matches_protected_path(path, PLATFORM_ADMIN_ONLY_PATHS)


def is_admin_only_path(path: str) -> bool:
    """Return whether an endpoint requires an administrator role."""
    return _matches_protected_path(path, ADMIN_ONLY_PATHS)


def _unique_json_object(pairs):
    """Reject duplicate keys so credential claims cannot be silently overridden."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result

def load_token_registry(raw: str | None = None) -> dict[str, Principal]:
    """Parse CLOUDOPS_API_TOKENS as {token: {subject, role, tenant_id}}."""
    raw = os.getenv("CLOUDOPS_API_TOKENS") if raw is None else raw
    if not raw:
        return {}
    try:
        values = json.loads(raw, object_pairs_hook=_unique_json_object)
    except (TypeError, ValueError) as exc:
        raise RuntimeError("CLOUDOPS_API_TOKENS must be a JSON object") from exc
    if not isinstance(values, dict):
        raise RuntimeError("CLOUDOPS_API_TOKENS must be a JSON object")
    registry: dict[str, Principal] = {}
    for token, claims in values.items():
        if (
            not isinstance(token, str)
            or not token
            or not _BEARER_TOKEN_PATTERN.fullmatch(token)
            or not isinstance(claims, dict)
        ):
            raise RuntimeError(
                "Each API token must use RFC 6750 bearer-token characters and map to a claims object"
            )
        subject, role, tenant_id = (claims.get(key) for key in ("subject", "role", "tenant_id"))
        if not all(isinstance(value, str) and value.strip() for value in (subject, role, tenant_id)):
            raise RuntimeError("API token claims require subject, role, and tenant_id")
        if role not in ROLE_LEVEL:
            raise RuntimeError(f"Unsupported API token role: {role}")
        expires_at = claims.get("exp")
        if expires_at is not None:
            if not isinstance(expires_at, (int, float)) or isinstance(expires_at, bool):
                raise RuntimeError("API token exp must be a finite positive Unix timestamp")
            try:
                expires_at = float(expires_at)
            except (OverflowError, TypeError, ValueError) as exc:
                raise RuntimeError(
                    "API token exp must be a finite positive Unix timestamp"
                ) from exc
            if not math.isfinite(expires_at) or expires_at <= 0:
                raise RuntimeError("API token exp must be a finite positive Unix timestamp")
        registry[token] = Principal(subject.strip(), role, tenant_id.strip(), expires_at)
    return registry


class AccessControlMiddleware(BaseHTTPMiddleware):
    def __init__(
        self,
        app,
        mode: str | None = None,
        tokens: dict[str, Principal] | None = None,
        environment: str | None = None,
        require_token_expiration: bool | None = None,
    ):
        super().__init__(app)
        self.mode = (mode or os.getenv("CLOUDOPS_AUTH_MODE", "development")).lower()
        if self.mode not in {"development", "token"}:
            raise RuntimeError("CLOUDOPS_AUTH_MODE must be 'development' or 'token'")
        self.environment = (environment or os.getenv("CLOUDOPS_ENV", "development")).lower()
        if self.environment not in {"development", "staging", "production"}:
            raise RuntimeError("CLOUDOPS_ENV must be 'development', 'staging', or 'production'")
        if self.environment in {"staging", "production"} and self.mode != "token":
            raise RuntimeError(
                f"CLOUDOPS_AUTH_MODE=token is required when CLOUDOPS_ENV={self.environment}"
            )
        self.tokens = load_token_registry() if tokens is None else tokens
        if self.mode == "token" and not self.tokens:
            raise RuntimeError("CLOUDOPS_API_TOKENS is required when CLOUDOPS_AUTH_MODE=token")

        configured_expiration = os.getenv("CLOUDOPS_REQUIRE_TOKEN_EXPIRATION")
        if require_token_expiration is not None:
            if not isinstance(require_token_expiration, bool):
                raise RuntimeError("require_token_expiration must be a boolean")
            self.require_token_expiration = require_token_expiration
        elif configured_expiration is None:
            self.require_token_expiration = self.environment in {"staging", "production"}
        else:
            normalized_expiration = configured_expiration.strip().lower()
            if normalized_expiration in {"1", "true", "yes", "on"}:
                self.require_token_expiration = True
            elif normalized_expiration in {"0", "false", "no", "off"}:
                self.require_token_expiration = False
            else:
                raise RuntimeError(
                    "CLOUDOPS_REQUIRE_TOKEN_EXPIRATION must be a boolean"
                )

        if self.mode == "token" and self.require_token_expiration:
            if any(principal.expires_at is None for principal in self.tokens.values()):
                raise RuntimeError(
                    "Every CLOUDOPS_API_TOKENS entry must include exp when "
                    "CLOUDOPS_REQUIRE_TOKEN_EXPIRATION=true"
                )

    async def dispatch(self, request: Request, call_next):
        if request.url.path in PUBLIC_PATHS or request.method == "OPTIONS":
            return await call_next(request)

        if self.mode == "development":
            request.state.principal = Principal("local-development", "admin", "local")
            request.state.tenant_id = "local"
            request.state.tenant_scoped = False
            return await call_next(request)

        authorization_headers = [
            value
            for name, value in request.scope.get("headers", [])
            if name.lower() == b"authorization"
        ]
        # Multiple Authorization fields and malformed bearer credentials can
        # be interpreted inconsistently by proxies and application servers.
        # Accept exactly one well-formed credential at this trust boundary.
        principal = None
        if len(authorization_headers) == 1:
            scheme, separator, token = authorization_headers[0].partition(b" ")
            if (
                separator
                and scheme.lower() == b"bearer"
                and token.isascii()
                and _BEARER_TOKEN_PATTERN.fullmatch(token.decode("ascii"))
            ):
                principal = self.tokens.get(token.decode("ascii"))
        if principal is None or (
            principal.expires_at is not None and time.time() >= principal.expires_at
        ):
            return JSONResponse(status_code=401, content={"detail": "Bearer token required"}, headers={"WWW-Authenticate": "Bearer"})

        if (
            is_platform_admin_only_path(request.url.path)
            and principal.role != "platform_admin"
        ):
            return JSONResponse(
                status_code=403,
                content={"detail": "Platform administrator role required"},
            )

        required_role = "admin" if is_admin_only_path(request.url.path) else (
            "reader" if request.method in {"GET", "HEAD"} else "operator"
        )
        if ROLE_LEVEL[principal.role] < ROLE_LEVEL[required_role]:
            return JSONResponse(status_code=403, content={"detail": "Insufficient role"})

        requested_tenant = request.headers.get("x-cloud-tenant")
        if requested_tenant is not None and requested_tenant != principal.tenant_id:
            return JSONResponse(status_code=403, content={"detail": "Tenant access denied"})

        request.state.principal = principal
        request.state.tenant_id = principal.tenant_id
        request.state.tenant_scoped = True
        tenant_token = set_aws_tenant(principal.tenant_id)
        try:
            return await call_next(request)
        finally:
            reset_aws_tenant(tenant_token)


def require_role(principal: Principal, role: str) -> None:
    """Reusable guard for endpoints that need a role above the method default."""
    if role not in ROLE_LEVEL or ROLE_LEVEL.get(principal.role, 0) < ROLE_LEVEL[role]:
        raise HTTPException(status_code=403, detail="Insufficient role")
