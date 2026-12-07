"""Persist ETL outputs as queryable rows in the configured PostgreSQL database."""
from __future__ import annotations

import json

import psycopg2
from psycopg2.extras import Json, execute_values

from utils.config import get_db_config


def _ensure_tables(cursor) -> None:
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS public.etl_datasets (
            dataset_path TEXT PRIMARY KEY,
            row_count BIGINT NOT NULL DEFAULT 0,
            columns JSONB NOT NULL DEFAULT '[]'::jsonb,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS public.etl_records (
            dataset_path TEXT NOT NULL REFERENCES public.etl_datasets(dataset_path) ON DELETE CASCADE,
            row_number BIGINT NOT NULL,
            row_data JSONB NOT NULL,
            PRIMARY KEY (dataset_path, row_number)
        )
    """)


def persist_dataframe(dataset_path: str, frame) -> int:
    """Create the ETL tables and replace this dataset's rows atomically."""
    config = get_db_config()
    if not config.get("host") or not config.get("user") or not config.get("dbname"):
        raise RuntimeError("PostgreSQL is not configured for ETL loading.")

    records = json.loads(frame.to_json(orient="records", date_format="iso", default_handler=str))
    columns = [str(column) for column in frame.columns]

    with psycopg2.connect(**config) as connection:
        with connection.cursor() as cursor:
            _ensure_tables(cursor)
            cursor.execute("""
                INSERT INTO public.etl_datasets (dataset_path, row_count, columns, updated_at)
                VALUES (%s, %s, %s, now())
                ON CONFLICT (dataset_path) DO UPDATE SET
                    row_count = EXCLUDED.row_count,
                    columns = EXCLUDED.columns,
                    updated_at = now()
            """, (dataset_path, len(records), Json(columns)))
            cursor.execute("DELETE FROM public.etl_records WHERE dataset_path = %s", (dataset_path,))
            if records:
                execute_values(
                    cursor,
                    "INSERT INTO public.etl_records (dataset_path, row_number, row_data) VALUES %s",
                    [(dataset_path, index, Json(record)) for index, record in enumerate(records, start=1)],
                    page_size=1000,
                )
    return len(records)


def register_existing_files() -> dict[str, int]:
    """Load files already stored by the app into SQL once, then leave them alone."""
    from utils.etl_tools import ETLTools
    from utils.file_storage import NeonFileStorage

    config = get_db_config()
    with psycopg2.connect(**config) as connection:
        with connection.cursor() as cursor:
            _ensure_tables(cursor)
            cursor.execute("SELECT dataset_path FROM public.etl_datasets")
            registered = {row[0] for row in cursor.fetchall()}

    etl = ETLTools()
    files = NeonFileStorage.list_files()
    loaded_files = loaded_rows = 0
    for item in files:
        path = item.get("path", "")
        if not path or path in registered or path.rsplit(".", 1)[-1].lower() not in {"csv", "json", "parquet"}:
            continue
        frame = etl.read_frame(path)
        loaded_rows += persist_dataframe(path, frame)
        loaded_files += 1
    return {"files_loaded": loaded_files, "rows_loaded": loaded_rows}

