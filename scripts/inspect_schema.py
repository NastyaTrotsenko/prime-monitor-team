"""Print accessible database table/column metadata without reading student rows."""

from __future__ import annotations

from sqlalchemy import create_engine, inspect

from prime.config import get_settings


def main() -> None:
    settings = get_settings()
    if not settings.database_url:
        raise SystemExit("PRIME_DSN не задан: внесите строку подключения из /db в локальный .env")
    url = settings.database_url
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url.removeprefix("postgresql://")
    try:
        engine = create_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": 10})
        inspector = inspect(engine)
        # Inspect only the shared read-only course schema; do not expose the
        # student's personal schema name or unrelated database metadata.
        schema = settings.database_schema
        for table in inspector.get_table_names(schema=schema):
            print(f"{schema}.{table}")
            for column in inspector.get_columns(table, schema=schema):
                print(f"  {column['name']}: {column['type']}")
        engine.dispose()
    except Exception as exc:
        # Do not print exception text; SQLAlchemy connection errors can include credentials.
        raise SystemExit(f"Не удалось прочитать схему базы ({type(exc).__name__})") from None


if __name__ == "__main__":
    main()
