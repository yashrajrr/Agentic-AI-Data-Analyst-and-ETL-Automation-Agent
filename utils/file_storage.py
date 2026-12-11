"""Persistent file storage for Vercel's read-only function filesystem.

Files are kept in a private Neon schema so uploads and ETL outputs survive
deployments and can be read by any function instance.
"""
from __future__ import annotations

import mimetypes
from pathlib import Path, PurePosixPath
from typing import Any

from psycopg2 import Binary

from utils.config import connect_db


class NeonFileStorage:
    ROOT = Path(__file__).resolve().parent.parent
    ALLOWED_FOLDERS = {"extract", "transform", "uploads"}
    FORMATS = {".csv", ".json", ".parquet"}
    SCHEMA = "agent_internal"
    TABLE = "files"
    HISTORY_KEY = "system/history.json"

    @classmethod
    def _data_key(cls, file_path: str | Path) -> str:
        path = Path(file_path)
        if path.is_absolute():
            try:
                path = path.resolve().relative_to(cls.ROOT.resolve())
            except ValueError as exc:
                raise ValueError("File must be under the app's data directory.") from exc

        relative = PurePosixPath(path.as_posix())
        parts = relative.parts
        if (
            len(parts) < 3
            or parts[0] != "data"
            or parts[1] not in cls.ALLOWED_FOLDERS
            or any(part in {".", ".."} for part in parts)
            or PurePosixPath(parts[-1]).suffix.lower() not in cls.FORMATS
        ):
            raise ValueError("File must be a CSV, JSON, or Parquet file under data/extract, data/transform, or data/uploads.")
        return relative.as_posix()

    @classmethod
    def _connect(cls):
        connection = connect_db()
        try:
            with connection.cursor() as cursor:
                cursor.execute(f"CREATE SCHEMA IF NOT EXISTS {cls.SCHEMA}")
                cursor.execute(f"""
                    CREATE TABLE IF NOT EXISTS {cls.SCHEMA}.{cls.TABLE} (
                        file_key text PRIMARY KEY,
                        content bytea NOT NULL,
                        content_type text NOT NULL,
                        size_bytes bigint NOT NULL CHECK (size_bytes >= 0),
                        updated_at timestamptz NOT NULL DEFAULT now()
                    )
                """)
            connection.commit()
            return connection
        except Exception:
            connection.rollback()
            connection.close()
            raise

    @classmethod
    def _get_key(cls, key: str) -> tuple[bytes, str] | None:
        connection = cls._connect()
        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    f"SELECT content, content_type FROM {cls.SCHEMA}.{cls.TABLE} WHERE file_key = %s",
                    (key,),
                )
                row = cursor.fetchone()
                connection.commit()
                if row is None:
                    return None
                content = row[0]
                if isinstance(content, memoryview):
                    content = content.tobytes()
                return bytes(content), str(row[1])
        finally:
            connection.close()

    @classmethod
    def _put_key(cls, key: str, content: bytes, content_type: str) -> None:
        connection = cls._connect()
        try:
            with connection.cursor() as cursor:
                cursor.execute(f"""
                    INSERT INTO {cls.SCHEMA}.{cls.TABLE}
                        (file_key, content, content_type, size_bytes, updated_at)
                    VALUES (%s, %s, %s, %s, now())
                    ON CONFLICT (file_key) DO UPDATE SET
                        content = EXCLUDED.content,
                        content_type = EXCLUDED.content_type,
                        size_bytes = EXCLUDED.size_bytes,
                        updated_at = now()
                """, (key, Binary(content), content_type, len(content)))
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    @classmethod
    def read_file(cls, file_path: str | Path) -> tuple[bytes, str]:
        key = cls._data_key(file_path)
        result = cls._get_key(key)
        if result is None:
            raise FileNotFoundError(f"Data file not found: {key}")
        return result

    @classmethod
    def write_file(cls, file_path: str | Path, content: bytes, content_type: str | None = None) -> str:
        key = cls._data_key(file_path)
        resolved_type = content_type or mimetypes.guess_type(key)[0] or "application/octet-stream"
        cls._put_key(key, content, resolved_type)
        return key

    @classmethod
    def file_exists(cls, file_path: str | Path) -> bool:
        return cls._get_key(cls._data_key(file_path)) is not None

    @classmethod
    def delete_file(cls, file_path: str | Path) -> bool:
        key = cls._data_key(file_path)
        connection = cls._connect()
        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    f"DELETE FROM {cls.SCHEMA}.{cls.TABLE} WHERE file_key = %s",
                    (key,),
                )
                deleted = cursor.rowcount > 0
            connection.commit()
            return deleted
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    @classmethod
    def list_files(cls) -> list[dict[str, Any]]:
        connection = cls._connect()
        try:
            with connection.cursor() as cursor:
                cursor.execute(f"""
                    SELECT file_key, size_bytes, updated_at
                    FROM {cls.SCHEMA}.{cls.TABLE}
                    WHERE file_key LIKE 'data/%'
                    ORDER BY updated_at DESC
                """)
                rows = cursor.fetchall()
                connection.commit()
        finally:
            connection.close()

        files = []
        for key, size, updated_at in rows:
            path = PurePosixPath(key)
            files.append({
                "folder": path.parts[1],
                "name": path.name,
                "path": path.as_posix(),
                "size": size,
                "modified": updated_at.isoformat(),
            })
        return files

    @classmethod
    def read_history(cls) -> bytes | None:
        result = cls._get_key(cls.HISTORY_KEY)
        return result[0] if result else None

    @classmethod
    def write_history(cls, content: bytes) -> None:
        cls._put_key(cls.HISTORY_KEY, content, "application/json")
