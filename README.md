# Easy-CMDB-REST-API

A REST API for Easy CMDB, a configuration management database for tracking IT assets (servers, applications, databases, network devices and more) and their lifecycle status.

Built with [FastAPI](https://fastapi.tiangolo.com/), [SQLModel](https://sqlmodel.tiangolo.com/) and [Pydantic Settings](https://docs.pydantic.dev/latest/concepts/pydantic_settings/).

## Requirements

- Python 3.14
- [uv](https://docs.astral.sh/uv/)
- [Docker](https://docs.docker.com/get-docker/), to run Keycloak locally

## Getting started

```bash
uv sync                 # install dependencies into .venv
docker compose up -d    # start Keycloak (identity provider) on http://localhost:8080
uv run fastapi dev      # start the development server with auto-reload
```

The API is then available at <http://localhost:8000>, with interactive docs at:

- Swagger UI: <http://localhost:8000/docs> (use **Authorize** to log in; see [Authentication](#authentication-and-authorisation))
- ReDoc: <http://localhost:8000/redoc>

The database tables are created automatically on startup. By default the data is stored in a local SQLite file, `cmdb.db`.

To run in production mode, use `uv run fastapi run`.

## Configuration

Settings are read from environment variables prefixed with `CMDB_`, or from a `.env` file in the project root.

| Variable             | Default                  | Description                                   |
| -------------------- | ------------------------ | --------------------------------------------- |
| `CMDB_APP_NAME`      | `Easy CMDB REST API`     | Title shown in the API docs                   |
| `CMDB_DATABASE_URL`  | `sqlite:///./cmdb.db`    | SQLAlchemy database URL                       |
| `CMDB_ECHO_SQL`      | `false`                  | Log every SQL statement (useful for debugging) |
| `CMDB_MAX_BODY_SIZE` | `1048576` (1 MiB)        | Maximum request body size in bytes            |
| `CMDB_OIDC_ISSUER`   | `http://localhost:8080/realms/easy-cmdb` | Keycloak realm URL; must exactly match the tokens' `iss` claim |
| `CMDB_OIDC_AUDIENCE` | `easy-cmdb-api`          | This API's Keycloak client ID; tokens must include it in `aud` |
| `CMDB_OIDC_JWKS_URL` | `<issuer>/protocol/openid-connect/certs` | Where to fetch Keycloak's token signing keys |
| `CMDB_OIDC_SWAGGER_CLIENT_ID` | `easy-cmdb-swagger` | Public client used by the Swagger UI **Authorize** button |

Example `.env`:

```dotenv
CMDB_DATABASE_URL=sqlite:///./cmdb.db
CMDB_ECHO_SQL=true
```

`.env` is git-ignored. Don't commit credentials.

## Authentication and authorisation

The API uses [Keycloak](https://www.keycloak.org/) as its OpenID Connect identity provider. It never handles passwords: clients get an access token from Keycloak and send it on every request as `Authorization: Bearer <token>`. The API checks the token's signature against Keycloak's published keys (cached locally), and its issuer, audience and expiry.

Access is controlled by client roles on the `easy-cmdb-api` Keycloak client:

| Role              | List / read | Create / update | Delete |
| ----------------- | :---------: | :-------------: | :----: |
| `reader`          | ✓           |                 |        |
| `editor`          | ✓           | ✓               |        |
| `admin`           | ✓           | ✓               | ✓      |
| `discovery-agent` | ✓           | ✓               |        |

- **401 Unauthorized:** the token is missing, invalid or expired.
- **403 Forbidden:** the token is valid, but its roles don't allow the action.
- **Public endpoint:** `/health` needs no token.

### Local Keycloak

`docker compose up -d` starts Keycloak in development mode and imports the realm from [keycloak/easy-cmdb-realm.json](keycloak/easy-cmdb-realm.json). It includes:

| Client                | Purpose                                                                 |
| --------------------- | ----------------------------------------------------------------------- |
| `easy-cmdb-api`       | Represents this API and holds its roles; it cannot obtain tokens itself |
| `easy-cmdb-swagger`   | Public client for the Swagger UI login (authorization code with PKCE)   |
| `easy-cmdb-discovery` | Example service account with the `discovery-agent` role                 |

Test users `reader`, `editor` and `admin` each have the matching role, and their password is the same as their username. The Keycloak admin console is at <http://localhost:8080/admin> (username and password `admin`).

> **These credentials are for local development only.** The realm file and `compose.yaml` must not be used in production.

**Using the API docs:** open <http://localhost:8000/docs>, click **Authorize**, leave the client secret empty, and log in as one of the test users.

**Calling the API as a service account** (client credentials flow):

```bash
TOKEN=$(curl -s http://localhost:8080/realms/easy-cmdb/protocol/openid-connect/token \
  -d grant_type=client_credentials \
  -d client_id=easy-cmdb-discovery \
  -d client_secret=dev-only-discovery-secret | jq -r .access_token)

curl -H "Authorization: Bearer $TOKEN" http://localhost:8000/configuration-items/
```

Access tokens last 5 minutes. Use `localhost` consistently in URLs: the token's issuer must exactly match `CMDB_OIDC_ISSUER`, and Keycloak sets it from the URL used to request the token.

## API overview

| Method   | Path                          | Description                          |
| -------- | ----------------------------- | ------------------------------------ |
| `GET`    | `/health`                     | Service and database health check (no token needed) |
| `GET`    | `/configuration-items/`       | List configuration items             |
| `POST`   | `/configuration-items/`       | Create a configuration item          |
| `GET`    | `/configuration-items/{id}`   | Get a configuration item             |
| `PATCH`  | `/configuration-items/{id}`   | Partially update a configuration item |
| `DELETE` | `/configuration-items/{id}`   | Delete a configuration item          |

Listing supports these query parameters:

- `ci_type`: filter by type (`server`, `virtual_machine`, `application`, `database`, `network_device`, `storage`, `service`, `other`)
- `status`: filter by status (`planned`, `active`, `maintenance`, `retired`)
- `offset` / `limit`: pagination (`limit` defaults to 50, maximum 100)

Example, with `$TOKEN` obtained as shown above:

```bash
curl -X POST http://localhost:8000/configuration-items/ \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"name": "web-01", "ci_type": "server", "status": "active", "owner": "ops"}'

curl -H "Authorization: Bearer $TOKEN" \
  'http://localhost:8000/configuration-items/?ci_type=server&status=active'
```

See `/docs` for full request and response schemas.

## Project structure

```text
src/easy_cmdb_rest_api/
├── main.py                 # App factory, lifespan and router registration
├── auth.py                 # Token verification, roles and permission checks
├── config.py               # Settings (CMDB_* environment variables)
├── database.py             # Database engine and session dependency
├── models.py               # SQLModel table and request/response models
└── routers/
    ├── health.py           # /health
    └── configuration_items.py  # /configuration-items
tests/                      # pytest suite (in-memory SQLite; signs its own test tokens)
keycloak/easy-cmdb-realm.json  # Local development Keycloak realm
compose.yaml                # Local Keycloak
```

## Development

```bash
uv run pytest                    # run the tests (Keycloak not needed)
uv run ruff check .              # lint
uv run ruff format .             # format
uv run ty check src tests        # type-check
```

The [CI workflow](.github/workflows/ci.yml) runs the same checks on every pull request and push to `main`. It also fails if `uv.lock` is out of date with `pyproject.toml`.

Add dependencies with `uv add <package>`, or `uv add --dev <package>` for development-only tools.

## Security scanning

The [Security workflow](.github/workflows/security.yml) runs on every pull request, on pushes to `main`, weekly, and on demand. Any finding fails the build.

| Check            | Type | What it covers                                                   |
| ---------------- | ---- | ---------------------------------------------------------------- |
| Bandit           | SAST | Common Python security issues in `src/`                          |
| Semgrep          | SAST | Python, FastAPI and GitHub Actions rulesets across the repo      |
| pip-audit        | SCA  | Known vulnerabilities in every package pinned in `uv.lock`       |

[Dependabot](.github/dependabot.yml) proposes weekly updates for Python packages, GitHub Actions and the Keycloak image, waiting 7 days after each release.

To run the same scans locally:

```bash
uvx bandit --recursive src
uvx semgrep scan --config p/python --config p/fastapi --config p/github-actions --metrics=off --error
uv export --frozen --no-emit-project --all-groups --format requirements-txt -o /tmp/req.txt \
  && uvx pip-audit -r /tmp/req.txt --disable-pip --strict
```

## Roadmap

- Database migrations with Alembic (tables are currently created on startup)
- Audit trail: record who changed which configuration item, when, and what changed
- Relationships between configuration items

## License

Released under the [MIT License](LICENSE).
