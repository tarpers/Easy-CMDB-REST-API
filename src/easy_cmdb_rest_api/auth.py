"""Authentication and authorisation using OpenID Connect access tokens (Keycloak).

The API never sees passwords. Clients obtain an access token from Keycloak and
send it as `Authorization: Bearer <token>`. Each request's token is verified
locally against Keycloak's published signing keys (fetched once and cached),
and the caller's roles are read from the token's `resource_access` claim for
this API's client.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from functools import lru_cache
from typing import Annotated, Any

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2AuthorizationCodeBearer

from easy_cmdb_rest_api.config import get_settings

logger = logging.getLogger(__name__)


class Role(StrEnum):
    """Client roles defined on the API's Keycloak client."""

    READER = "reader"
    EDITOR = "editor"
    ADMIN = "admin"
    DISCOVERY_AGENT = "discovery-agent"


class Permission(StrEnum):
    CI_READ = "ci:read"
    CI_WRITE = "ci:write"
    CI_DELETE = "ci:delete"


ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.READER: frozenset({Permission.CI_READ}),
    Role.EDITOR: frozenset({Permission.CI_READ, Permission.CI_WRITE}),
    Role.ADMIN: frozenset(Permission),
    # Discovery agents need to read CIs to find existing ones before updating.
    Role.DISCOVERY_AGENT: frozenset({Permission.CI_READ, Permission.CI_WRITE}),
}


@dataclass(frozen=True)
class Principal:
    """The authenticated caller: a user or a service account."""

    subject: str
    username: str | None
    roles: frozenset[Role]

    @property
    def permissions(self) -> frozenset[Permission]:
        return frozenset().union(*(ROLE_PERMISSIONS[role] for role in self.roles))


def principal_from_claims(claims: dict[str, Any], audience: str) -> Principal:
    """Build a Principal from verified token claims. Unknown roles are ignored."""
    resource_access = claims.get("resource_access")
    client_access = (
        resource_access.get(audience) if isinstance(resource_access, dict) else None
    )
    raw_roles = client_access.get("roles") if isinstance(client_access, dict) else None
    roles = frozenset(
        Role(role)
        for role in (raw_roles if isinstance(raw_roles, list) else [])
        if role in Role
    )
    username = claims.get("preferred_username")
    return Principal(
        subject=claims["sub"],
        username=username if isinstance(username, str) else None,
        roles=roles,
    )


SigningKeyResolver = Callable[[str], Any]
"""Given a raw token, return the public key to verify its signature with."""


@dataclass(frozen=True)
class TokenVerifier:
    issuer: str
    audience: str
    resolve_signing_key: SigningKeyResolver
    # Asymmetric only: never accept HS* (shared secret) or "none".
    algorithms: tuple[str, ...] = ("RS256",)
    leeway_seconds: int = 30

    def verify(self, token: str) -> dict[str, Any]:
        """Verify signature, issuer, audience and expiry; return the claims.

        Raises `jwt.PyJWTError` (or a subclass) if the token is not acceptable.
        """
        return jwt.decode(
            token,
            self.resolve_signing_key(token),
            algorithms=list(self.algorithms),
            audience=self.audience,
            issuer=self.issuer,
            leeway=self.leeway_seconds,
            options={"require": ["exp", "iat", "iss", "aud", "sub"]},
        )


@lru_cache
def get_token_verifier() -> TokenVerifier:
    settings = get_settings()
    jwks_client = jwt.PyJWKClient(
        settings.resolved_jwks_url, cache_keys=True, lifespan=300, timeout=5
    )
    return TokenVerifier(
        issuer=settings.oidc_issuer,
        audience=settings.oidc_audience,
        resolve_signing_key=lambda token: (
            jwks_client.get_signing_key_from_jwt(token).key
        ),
    )


TokenVerifierDep = Annotated[TokenVerifier, Depends(get_token_verifier)]

_settings = get_settings()
# Reads the bearer token from the Authorization header, and drives the
# "Authorize" button in /docs (authorization code flow with PKCE).
oauth2_scheme = OAuth2AuthorizationCodeBearer(
    authorizationUrl=f"{_settings.oidc_issuer}/protocol/openid-connect/auth",
    tokenUrl=f"{_settings.oidc_issuer}/protocol/openid-connect/token",
    auto_error=False,
)


def _unauthorized(error: str | None = None) -> HTTPException:
    www_authenticate = f'Bearer error="{error}"' if error else "Bearer"
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Not authenticated" if error is None else "Invalid or expired token",
        headers={"WWW-Authenticate": www_authenticate},
    )


def get_current_principal(
    token: Annotated[str | None, Depends(oauth2_scheme)],
    verifier: TokenVerifierDep,
) -> Principal:
    if not token:
        raise _unauthorized()
    try:
        claims = verifier.verify(token)
    except jwt.PyJWKClientConnectionError:
        logger.exception("Could not fetch signing keys from the identity provider")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Identity provider unavailable",
        ) from None
    except jwt.PyJWTError as exc:
        # Log only the error type: some decode errors can echo parts of the input.
        logger.info("Authentication failed: %s", type(exc).__name__)
        raise _unauthorized("invalid_token") from None
    return principal_from_claims(claims, verifier.audience)


CurrentPrincipalDep = Annotated[Principal, Depends(get_current_principal)]


def require_permission(permission: Permission) -> Callable[[Principal], Principal]:
    """Dependency factory: 403 unless the caller's roles grant `permission`."""

    def dependency(principal: CurrentPrincipalDep) -> Principal:
        if permission not in principal.permissions:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient permissions",
            )
        return principal

    return dependency


RequireCIRead = Depends(require_permission(Permission.CI_READ))
RequireCIWrite = Depends(require_permission(Permission.CI_WRITE))
RequireCIDelete = Depends(require_permission(Permission.CI_DELETE))
