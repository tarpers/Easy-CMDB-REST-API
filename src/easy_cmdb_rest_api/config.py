from functools import lru_cache
from typing import Annotated

from fastapi import Depends
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings, loaded from environment variables or a `.env` file.

    Variables are prefixed with `CMDB_`, e.g. `CMDB_DATABASE_URL`.
    """

    model_config = SettingsConfigDict(
        env_prefix="CMDB_", env_file=".env", extra="ignore"
    )

    app_name: str = "Easy CMDB REST API"
    database_url: str = "sqlite:///./cmdb.db"
    echo_sql: bool = False
    max_body_size: int = 1_048_576  # 1 MiB

    # OpenID Connect (Keycloak). Defaults match the local dev realm in compose.yaml.
    oidc_issuer: str = "http://localhost:8080/realms/easy-cmdb"
    """Token issuer; must exactly match the `iss` claim in access tokens."""
    oidc_audience: str = "easy-cmdb-api"
    """This API's client ID: tokens must list it in `aud`; roles are read from it."""
    oidc_jwks_url: str | None = None
    """Signing keys URL; defaults to `<issuer>/protocol/openid-connect/certs`."""
    oidc_swagger_client_id: str = "easy-cmdb-swagger"
    """Public client used by the Swagger UI "Authorize" button."""

    @property
    def resolved_jwks_url(self) -> str:
        return self.oidc_jwks_url or f"{self.oidc_issuer}/protocol/openid-connect/certs"


@lru_cache
def get_settings() -> Settings:
    return Settings()


SettingsDep = Annotated[Settings, Depends(get_settings)]
