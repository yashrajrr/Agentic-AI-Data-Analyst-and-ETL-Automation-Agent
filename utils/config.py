import os
import time

import psycopg2
from urllib.parse import parse_qsl, unquote, urlparse


def _first_env(*names: str) -> str | None:
    for name in names:
        value = os.environ.get(name)
        if value:
            return value
    return None


def get_db_config() -> dict[str, object]:
    """Return a psycopg2 config, preferring Vercel's connected Neon resource."""
    # Vercel Marketplace variables can be prefixed with the resource name
    # (AGENTDB_ here). Prefer those over generic PostgreSQL URL variables.
    database_url = _first_env(
        "AGENTDB_DATABASE_URL",
        "AGENTDB_POSTGRES_URL",
        "AGENTDB_POSTGRES_PRISMA_URL",
        "AGENTDB_POSTGRES_URL_NON_POOLING",
        "AGENTDB_DATABASE_URL_UNPOOLED",
        "DATABASE_URL",
        "POSTGRES_URL",
        "POSTGRES_PRISMA_URL",
        "POSTGRES_URL_NON_POOLING",
        "DATABASE_URL_UNPOOLED",
    )
    if database_url:
        parsed = urlparse(database_url)
        query = dict(parse_qsl(parsed.query))
        host = parsed.hostname
        config: dict[str, object] = {
            "host": host,
            "port": parsed.port or 5432,
            "user": unquote(parsed.username or ""),
            "password": unquote(parsed.password or ""),
            "dbname": unquote(parsed.path.lstrip("/")),
        }
        if "sslmode" in query:
            config["sslmode"] = query["sslmode"]
        elif host and host.endswith(".neon.tech"):
            config["sslmode"] = "require"
        return config

    host = _first_env(
        "AGENTDB_PGHOST",
        "AGENTDB_POSTGRES_HOST",
        "AGENTDB_PGHOST_UNPOOLED",
        "POSTGRES_HOST",
        "PGHOST",
        "host",
    ) or "localhost"
    database = _first_env(
        "AGENTDB_PGDATABASE",
        "AGENTDB_POSTGRES_DATABASE",
        "POSTGRES_DB",
        "PGDATABASE",
        "database",
    )
    config = {
        "host": host,
        "port": int(_first_env("AGENTDB_PGPORT", "POSTGRES_PORT", "PGPORT", "port") or 5432),
        "user": _first_env(
            "AGENTDB_PGUSER",
            "AGENTDB_POSTGRES_USER",
            "POSTGRES_USER",
            "PGUSER",
            "user",
        ),
        "password": _first_env(
            "AGENTDB_PGPASSWORD",
            "AGENTDB_POSTGRES_PASSWORD",
            "POSTGRES_PASSWORD",
            "PGPASSWORD",
            "password",
        ),
        "dbname": database,
    }
    sslmode = _first_env("AGENTDB_PGSSLMODE", "PGSSLMODE")
    if sslmode:
        config["sslmode"] = sslmode
    elif host.endswith(".neon.tech"):
        config["sslmode"] = "require"
    return config


def get_display_database_name() -> str | None:
    config = get_db_config()
    value = config.get("dbname")
    return str(value) if value else None



def connect_db(config: dict[str, object] | None = None):
    """Open PostgreSQL, briefly retrying Neon compute wake-up errors."""
    settings = dict(config or get_db_config())
    settings.setdefault("connect_timeout", 5)
    delays = (0.5, 1.0, 2.0)
    for attempt in range(len(delays) + 1):
        try:
            return psycopg2.connect(**settings)
        except psycopg2.OperationalError as exc:
            if "couldn't connect to compute node" not in str(exc).lower() or attempt == len(delays):
                raise
            time.sleep(delays[attempt])
