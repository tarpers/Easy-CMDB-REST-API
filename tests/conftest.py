import time
from collections.abc import Callable, Iterator
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from easy_cmdb_rest_api.auth import TokenVerifier, get_token_verifier
from easy_cmdb_rest_api.database import get_session
from easy_cmdb_rest_api.main import app

ISSUER = "https://keycloak.test/realms/easy-cmdb"
AUDIENCE = "easy-cmdb-api"

TokenFactory = Callable[..., str]


@pytest.fixture(scope="session")
def signing_key() -> rsa.RSAPrivateKey:
    """Stands in for Keycloak's realm signing key."""
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="session")
def token_verifier(signing_key: rsa.RSAPrivateKey) -> TokenVerifier:
    public_key = signing_key.public_key()
    return TokenVerifier(
        issuer=ISSUER, audience=AUDIENCE, resolve_signing_key=lambda _token: public_key
    )


@pytest.fixture(scope="session")
def make_token(signing_key: rsa.RSAPrivateKey) -> TokenFactory:
    """Create a Keycloak-shaped access token granting the given client roles.

    Override claims with keyword arguments; pass `None` to remove a claim.
    """

    def factory(
        *roles: str,
        key: Any = None,
        algorithm: str = "RS256",
        **claim_overrides: Any,
    ) -> str:
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": ISSUER,
            "aud": [AUDIENCE, "account"],
            "sub": "3f0c9d2e-user",
            "preferred_username": "test-user",
            "iat": now,
            "exp": now + 300,
            "resource_access": {AUDIENCE: {"roles": list(roles)}},
        } | claim_overrides
        claims = {name: value for name, value in claims.items() if value is not None}
        return jwt.encode(claims, signing_key if key is None else key, algorithm)

    return factory


@pytest.fixture
def session() -> Iterator[Session]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


@pytest.fixture
def anonymous_client(
    session: Session, token_verifier: TokenVerifier
) -> Iterator[TestClient]:
    """A client that sends no access token."""
    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[get_token_verifier] = lambda: token_verifier
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()


@pytest.fixture
def client(anonymous_client: TestClient, make_token: TokenFactory) -> TestClient:
    """A client authenticated as an admin (allowed to do everything)."""
    anonymous_client.headers["Authorization"] = f"Bearer {make_token('admin')}"
    return anonymous_client
