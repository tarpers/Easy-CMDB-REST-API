import time
from collections.abc import Callable

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from sqlmodel import Session

from easy_cmdb_rest_api.auth import (
    Role,
    TokenVerifier,
    get_token_verifier,
    principal_from_claims,
)
from easy_cmdb_rest_api.main import app
from easy_cmdb_rest_api.models import CIType, ConfigurationItem

from .conftest import AUDIENCE, ISSUER, TokenFactory

URL = "/configuration-items/"


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# --- Authentication -------------------------------------------------------


def test_health_is_public(anonymous_client: TestClient) -> None:
    assert anonymous_client.get("/health").status_code == 200


def test_missing_token_returns_401(anonymous_client: TestClient) -> None:
    response = anonymous_client.get(URL)
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_non_bearer_scheme_returns_401(anonymous_client: TestClient) -> None:
    response = anonymous_client.get(
        URL, headers={"Authorization": "Basic dXNlcjpwdw=="}
    )
    assert response.status_code == 401


def _expired(make: TokenFactory) -> str:
    now = int(time.time())
    return make("admin", iat=now - 3600, exp=now - 600)


def _other_key(make: TokenFactory) -> str:
    return make("admin", key=rsa.generate_private_key(65537, 2048))


INVALID_TOKENS: dict[str, Callable[[TokenFactory], str]] = {
    "expired": _expired,
    "wrong-audience": lambda make: make("admin", aud="some-other-api"),
    "wrong-issuer": lambda make: make("admin", iss="https://evil.test/realms/x"),
    "signed-with-other-key": _other_key,
    "hs256-shared-secret": lambda make: make(
        "admin", key="not-a-secret-at-all-but-long-enough", algorithm="HS256"
    ),
    "alg-none": lambda make: make("admin", key="", algorithm="none"),
    "missing-sub": lambda make: make("admin", sub=None),
    "missing-exp": lambda make: make("admin", exp=None),
    "malformed": lambda _make: "not-a-jwt",
}


@pytest.mark.parametrize("build_token", INVALID_TOKENS.values(), ids=INVALID_TOKENS)
def test_invalid_token_returns_401(
    anonymous_client: TestClient,
    make_token: TokenFactory,
    build_token: Callable[[TokenFactory], str],
) -> None:
    response = anonymous_client.get(URL, headers=bearer(build_token(make_token)))
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == 'Bearer error="invalid_token"'


def test_token_within_clock_skew_leeway_is_accepted(
    anonymous_client: TestClient, make_token: TokenFactory
) -> None:
    now = int(time.time())
    token = make_token("reader", iat=now - 300, exp=now - 10)
    assert anonymous_client.get(URL, headers=bearer(token)).status_code == 200


def _verifier_raising(error: Exception) -> TokenVerifier:
    def resolve(_token: str) -> object:
        raise error

    return TokenVerifier(issuer=ISSUER, audience=AUDIENCE, resolve_signing_key=resolve)


def test_identity_provider_unreachable_returns_503(
    anonymous_client: TestClient, make_token: TokenFactory
) -> None:
    verifier = _verifier_raising(jwt.PyJWKClientConnectionError("connection refused"))
    app.dependency_overrides[get_token_verifier] = lambda: verifier
    response = anonymous_client.get(URL, headers=bearer(make_token("admin")))
    assert response.status_code == 503


def test_unknown_signing_key_returns_401(
    anonymous_client: TestClient, make_token: TokenFactory
) -> None:
    verifier = _verifier_raising(jwt.PyJWKClientError("Unable to find a signing key"))
    app.dependency_overrides[get_token_verifier] = lambda: verifier
    response = anonymous_client.get(URL, headers=bearer(make_token("admin")))
    assert response.status_code == 401


# --- Authorisation --------------------------------------------------------

ALLOWED_OPERATIONS: dict[str | None, set[str]] = {
    "reader": {"list", "read"},
    "editor": {"list", "read", "create", "update"},
    "discovery-agent": {"list", "read", "create", "update"},
    "admin": {"list", "read", "create", "update", "delete"},
    "superuser": set(),  # unknown role: grants nothing
    None: set(),  # authenticated, but no roles
}
OPERATIONS = ["list", "read", "create", "update", "delete"]


def _call(client: TestClient, operation: str, ci_id: int, token: str):
    headers = bearer(token)
    match operation:
        case "list":
            return client.get(URL, headers=headers)
        case "read":
            return client.get(f"{URL}{ci_id}", headers=headers)
        case "create":
            body = {"name": "new-ci", "ci_type": "server"}
            return client.post(URL, json=body, headers=headers)
        case "update":
            return client.patch(f"{URL}{ci_id}", json={"owner": "x"}, headers=headers)
        case "delete":
            return client.delete(f"{URL}{ci_id}", headers=headers)
    raise AssertionError(operation)


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("role", ALLOWED_OPERATIONS, ids=str)
def test_permission_matrix(
    anonymous_client: TestClient,
    session: Session,
    make_token: TokenFactory,
    role: str | None,
    operation: str,
) -> None:
    ci = ConfigurationItem(name="existing", ci_type=CIType.SERVER)
    session.add(ci)
    session.commit()
    assert ci.id is not None
    token = make_token(*([role] if role else []))

    response = _call(anonymous_client, operation, ci.id, token)

    if operation in ALLOWED_OPERATIONS[role]:
        assert response.is_success, response.text
    else:
        assert response.status_code == 403


def test_roles_for_other_clients_and_realm_are_ignored(
    anonymous_client: TestClient, make_token: TokenFactory
) -> None:
    token = make_token(
        resource_access={"some-other-client": {"roles": ["admin"]}},
        realm_access={"roles": ["admin"]},
    )
    assert anonymous_client.get(URL, headers=bearer(token)).status_code == 403


def test_principal_from_claims_reads_identity_and_client_roles() -> None:
    principal = principal_from_claims(
        {
            "sub": "abc",
            "preferred_username": "alice",
            "resource_access": {AUDIENCE: {"roles": ["editor", "uma_protection"]}},
        },
        AUDIENCE,
    )
    assert principal.subject == "abc"
    assert principal.username == "alice"
    assert principal.roles == {Role.EDITOR}


@pytest.mark.parametrize(
    "resource_access",
    [None, "admin", ["admin"], {AUDIENCE: "admin"}, {AUDIENCE: {"roles": "admin"}}],
)
def test_principal_from_claims_tolerates_malformed_roles(resource_access) -> None:
    principal = principal_from_claims(
        {"sub": "abc", "resource_access": resource_access}, AUDIENCE
    )
    assert principal.roles == frozenset()
