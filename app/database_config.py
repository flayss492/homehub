"""PostgreSQL connection settings from the environment."""
import os
from urllib.parse import quote_plus

from dotenv import load_dotenv

load_dotenv()

_REQUIRED = (
    'POSTGRES_HOST',
    'POSTGRES_PORT',
    'POSTGRES_DB',
    'POSTGRES_USER',
    'POSTGRES_PASSWORD',
)


class DatabaseConfigError(RuntimeError):
    """Raised when the PostgreSQL environment is incomplete or invalid."""


def postgres_settings() -> dict:
    """Return host/port/db/user/password from env. Raises DatabaseConfigError if any is missing."""
    missing = [name for name in _REQUIRED if not (os.environ.get(name) or '').strip()]
    if missing:
        raise DatabaseConfigError(
            'PostgreSQL is not configured. Set these environment variables: ' + ', '.join(missing)
        )
    port_raw = os.environ['POSTGRES_PORT'].strip()
    try:
        port = int(port_raw)
    except ValueError as exc:
        raise DatabaseConfigError(f'POSTGRES_PORT must be an integer, got {port_raw!r}') from exc
    return {
        'host': os.environ['POSTGRES_HOST'].strip(),
        'port': port,
        'database': os.environ['POSTGRES_DB'].strip(),
        'user': os.environ['POSTGRES_USER'].strip(),
        'password': os.environ['POSTGRES_PASSWORD'],
        'sslmode': (os.environ.get('POSTGRES_SSL') or '').strip() or None,
    }


def build_database_uri() -> str:
    """SQLAlchemy URI for the configured PostgreSQL database."""
    cfg = postgres_settings()
    user = quote_plus(cfg['user'])
    password = quote_plus(cfg['password'])
    uri = (
        f"postgresql+psycopg://{user}:{password}"
        f"@{cfg['host']}:{cfg['port']}/{quote_plus(cfg['database'])}"
    )
    if cfg['sslmode']:
        uri += f"?sslmode={quote_plus(cfg['sslmode'])}"
    return uri


def pg_environ() -> dict:
    """Environment for pg_dump / pg_restore / psql (PG* variables)."""
    cfg = postgres_settings()
    env = os.environ.copy()
    env['PGHOST'] = cfg['host']
    env['PGPORT'] = str(cfg['port'])
    env['PGDATABASE'] = cfg['database']
    env['PGUSER'] = cfg['user']
    env['PGPASSWORD'] = cfg['password']
    if cfg['sslmode']:
        env['PGSSLMODE'] = cfg['sslmode']
    return env
