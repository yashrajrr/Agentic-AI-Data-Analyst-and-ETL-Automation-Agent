"""Write ETL data to PostgreSQL tables named after their source files."""
from __future__ import annotations

import hashlib
import re
import unicodedata

import pandas as pd
from psycopg2 import sql
from psycopg2.extras import execute_values

from utils.config import connect_db, get_db_config


REGISTRY_SCHEMA = "agent_internal"
REGISTRY_TABLE = "etl_dataset_registry"


def _identifier(value: str, fallback: str) -> str:
    normalized = unicodedata.normalize("NFKD", str(value)).encode("ascii", "ignore").decode()
    result = re.sub(r"[^a-zA-Z0-9_]+", "_", normalized).strip("_").lower()
    if not result:
        result = fallback
    if result[0].isdigit():
        result = f"dataset_{result}"
    return result[:63]


def _column_names(columns) -> list[str]:
    names = []
    used = set()
    for index, column in enumerate(columns, start=1):
        base = _identifier(str(column), f"column_{index}")
        name = base
        suffix = 2
        while name in used:
            ending = f"_{suffix}"
            name = f"{base[:63 - len(ending)]}{ending}"
            suffix += 1
        names.append(name)
        used.add(name)
    return names


def _column_type(series) -> str:
    if pd.api.types.is_bool_dtype(series.dtype):
        return "BOOLEAN"
    if pd.api.types.is_integer_dtype(series.dtype):
        return "BIGINT"
    if pd.api.types.is_float_dtype(series.dtype):
        return "DOUBLE PRECISION"
    if pd.api.types.is_datetime64_any_dtype(series.dtype):
        return "TIMESTAMP WITHOUT TIME ZONE"
    return "TEXT"


def _python_value(value):
    if value is None:
        return None
    try:
        missing = pd.isna(value)
        if bool(missing):
            return None
    except (TypeError, ValueError):
        pass
    if hasattr(value, "to_pydatetime"):
        return value.to_pydatetime()
    if hasattr(value, "item"):
        return value.item()
    if isinstance(value, (dict, list, tuple)):
        return str(value)
    return value


def _resolve_table_name(cursor, dataset_path: str) -> str:
    cursor.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {} ").format(sql.Identifier(REGISTRY_SCHEMA)))
    cursor.execute(sql.SQL("""
        CREATE TABLE IF NOT EXISTS {}.{} (
            dataset_path TEXT PRIMARY KEY,
            table_name TEXT NOT NULL UNIQUE,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """).format(sql.Identifier(REGISTRY_SCHEMA), sql.Identifier(REGISTRY_TABLE)))

    cursor.execute(sql.SQL("SELECT table_name FROM {}.{} WHERE dataset_path = %s").format(
        sql.Identifier(REGISTRY_SCHEMA), sql.Identifier(REGISTRY_TABLE)), (dataset_path,))
    existing = cursor.fetchone()
    if existing:
        return existing[0]

    base = _identifier(dataset_path.rsplit("/", 1)[-1].rsplit(".", 1)[0], "dataset")
    candidate = base
    cursor.execute("SELECT to_regclass(%s)", (f"public.{candidate}",))
    occupied = cursor.fetchone()[0] is not None
    cursor.execute(sql.SQL("SELECT 1 FROM {}.{} WHERE table_name = %s").format(
        sql.Identifier(REGISTRY_SCHEMA), sql.Identifier(REGISTRY_TABLE)), (candidate,))
    registered = cursor.fetchone() is not None
    if occupied and not registered:
        suffix = hashlib.sha1(dataset_path.encode("utf-8")).hexdigest()[:8]
        candidate = f"{base[:54]}_{suffix}"
    elif registered:
        suffix = hashlib.sha1(dataset_path.encode("utf-8")).hexdigest()[:8]
        candidate = f"{base[:54]}_{suffix}"

    cursor.execute(sql.SQL("INSERT INTO {}.{} (dataset_path, table_name) VALUES (%s, %s)").format(
        sql.Identifier(REGISTRY_SCHEMA), sql.Identifier(REGISTRY_TABLE)), (dataset_path, candidate))
    return candidate


def persist_dataframe(dataset_path: str, frame) -> tuple[str, int]:
    """Create or refresh a safe, filename-based SQL table for a dataset."""
    config = get_db_config()
    if not config.get("host") or not config.get("user") or not config.get("dbname"):
        raise RuntimeError("PostgreSQL is not configured for ETL loading.")

    data = frame.copy()
    if len(data.columns) == 0:
        data = pd.DataFrame(columns=["value"])
    columns = _column_names(data.columns)
    types = [_column_type(data.iloc[:, index]) for index in range(len(columns))]
    rows = [tuple(_python_value(value) for value in row) for row in data.itertuples(index=False, name=None)]

    with connect_db(config) as connection:
        with connection.cursor() as cursor:
            table_name = _resolve_table_name(cursor, dataset_path)
            definitions = sql.SQL(", ").join(
                sql.SQL("{} {}").format(sql.Identifier(name), sql.SQL(kind))
                for name, kind in zip(columns, types)
            )
            cursor.execute(sql.SQL("CREATE TABLE IF NOT EXISTS public.{} ({})").format(
                sql.Identifier(table_name), definitions))

            cursor.execute("""
                SELECT column_name, data_type
                FROM information_schema.columns
                WHERE table_schema = 'public' AND table_name = %s
            """, (table_name,))
            existing_types = {name: data_type for name, data_type in cursor.fetchall()}
            for name, kind in zip(columns, types):
                if name not in existing_types:
                    cursor.execute(sql.SQL("ALTER TABLE public.{} ADD COLUMN {} {}").format(
                        sql.Identifier(table_name), sql.Identifier(name), sql.SQL(kind)))
                elif existing_types[name] != kind.lower():
                    cursor.execute(sql.SQL("ALTER TABLE public.{} ALTER COLUMN {} TYPE TEXT USING {}::text").format(
                        sql.Identifier(table_name), sql.Identifier(name), sql.Identifier(name)))
                    index = columns.index(name)
                    rows = [tuple(str(value) if position == index and value is not None else value
                                  for position, value in enumerate(row)) for row in rows]
                    types[index] = "TEXT"

            cursor.execute(sql.SQL("DELETE FROM public.{}").format(sql.Identifier(table_name)))
            if rows:
                insert_sql = sql.SQL("INSERT INTO public.{} ({}) VALUES %s").format(
                    sql.Identifier(table_name),
                    sql.SQL(", ").join(sql.Identifier(name) for name in columns),
                ).as_string(cursor)
                execute_values(cursor, insert_sql, rows, page_size=1000)
            cursor.execute(sql.SQL("UPDATE {}.{} SET updated_at = now() WHERE dataset_path = %s").format(
                sql.Identifier(REGISTRY_SCHEMA), sql.Identifier(REGISTRY_TABLE)), (dataset_path,))
    return table_name, len(rows)
