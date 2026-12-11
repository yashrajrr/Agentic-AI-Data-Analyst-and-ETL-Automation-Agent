"""File based extraction and analysis helpers for the ETL agent."""
from __future__ import annotations

import json
import ast
import io
import mimetypes
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import urljoin, urlparse

import pandas as pd
import requests
from utils.etl_database import persist_dataframe
from utils.file_storage import NeonFileStorage


class ETLTools:
    ROOT = Path(__file__).resolve().parent.parent
    DATA_DIR = ROOT / "data"
    ALLOWED_FOLDERS = {"extract", "transform", "uploads"}
    FORMATS = {"csv", "json", "parquet"}

    def _resolve_file(self, file_path: str) -> Path:
        path = Path(file_path)
        if not path.is_absolute():
            path = self.ROOT / path
        path = path.resolve()
        if self.DATA_DIR.resolve() not in path.parents or path.suffix.lower().lstrip(".") not in self.FORMATS:
            raise ValueError("File must be a CSV, JSON, or Parquet file under data/.")
        if not path.is_file():
            raise FileNotFoundError(f"Data file not found: {path}")
        return path

    @property
    def uses_remote_storage(self) -> bool:
        return os.environ.get("VERCEL") == "1"

    def file_exists(self, file_path: str) -> bool:
        if self.uses_remote_storage:
            return NeonFileStorage.file_exists(file_path)
        return self._resolve_file(file_path).is_file()

    @staticmethod
    def _to_frame(payload):
        # Support common API response shapes: lists, {results: []}, {data: []},
        # and ordinary objects. Keep nested values in normalized columns.
        if isinstance(payload, list):
            records = payload
        elif isinstance(payload, dict):
            records = next((payload[k] for k in ("results", "data", "items", "records")
                            if isinstance(payload.get(k), list)), payload)
        else:
            records = {"value": payload}
        if isinstance(records, dict):
            return pd.json_normalize(records)
        if isinstance(records, list):
            return pd.json_normalize(records) if records else pd.DataFrame()
        return pd.json_normalize({"value": records})

    def extract_load(self, url: str, output_folder: str = "data/extract", format: str = "csv") -> str:
        fmt = format.lower().lstrip(".")
        if fmt not in self.FORMATS:
            return f"Unsupported format: {format}. Choose csv, json, or parquet."
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return "Failed to extract data: a valid http(s) URL is required."
        folder = Path(output_folder)
        if not folder.is_absolute():
            folder = self.ROOT / folder
        folder = folder.resolve()
        if self.DATA_DIR.resolve() not in folder.parents or folder.relative_to(self.DATA_DIR.resolve()).parts[0] not in self.ALLOWED_FOLDERS:
            return "Failed to extract data: output folder must be under data/extract, data/transform, or data/uploads."
        try:
            pages = []
            next_url = url
            visited = set()
            for _ in range(50):
                if next_url in visited:
                    break
                visited.add(next_url)
                response = requests.get(next_url, timeout=(5, 30), headers={"Accept": "application/json"})
                response.raise_for_status()
                payload = response.json()
                pages.append(self._to_frame(payload))
                following = payload.get("next") if isinstance(payload, dict) else None
                if not following:
                    break
                next_url = urljoin(response.url, str(following))
                if urlparse(next_url).scheme not in {"http", "https"}:
                    raise ValueError("API returned an invalid pagination URL")
            frame = pd.concat(pages, ignore_index=True) if pages else pd.DataFrame()
            stem = re.sub(r"[^A-Za-z0-9_-]+", "_", parsed.path.rstrip("/").split("/")[-1] or "api_data")[:80]
            target = folder / f"{stem}.{fmt}"
            relative_target = target.relative_to(self.ROOT).as_posix()
            if self.uses_remote_storage:
                if fmt == "csv":
                    content = frame.to_csv(index=False).encode("utf-8")
                elif fmt == "json":
                    content = frame.to_json(orient="records", lines=True).encode("utf-8")
                else:
                    buffer = io.BytesIO()
                    frame.to_parquet(buffer, index=False)
                    content = buffer.getvalue()
                NeonFileStorage.write_file(
                    relative_target,
                    content,
                    mimetypes.guess_type(relative_target)[0],
                )
            else:
                folder.mkdir(parents=True, exist_ok=True)
                if fmt == "csv":
                    frame.to_csv(target, index=False)
                elif fmt == "json":
                    frame.to_json(target, orient="records", lines=True)
                else:
                    frame.to_parquet(target, index=False)
            table_name, loaded_rows = persist_dataframe(relative_target, frame)
            return (f"ETL complete: extracted {len(frame)} rows and {len(frame.columns)} columns, "
                    f"saved to {relative_target}, and loaded {loaded_rows} rows into SQL table '{table_name}'.")
        except (requests.RequestException, ValueError, json.JSONDecodeError) as exc:
            return f"Failed to extract data: {exc}"
        except Exception as exc:
            return f"Failed to save extracted data: {exc}"

    def read_frame(self, file_path: str) -> pd.DataFrame:
        if self.uses_remote_storage:
            content, _content_type = NeonFileStorage.read_file(file_path)
            source = io.BytesIO(content)
            suffix = Path(file_path).suffix.lower()
            if suffix == ".csv":
                return pd.read_csv(source)
            if suffix == ".json":
                try:
                    return pd.read_json(source, lines=True)
                except ValueError:
                    source.seek(0)
                    return pd.read_json(source)
            return pd.read_parquet(source)
        path = self._resolve_file(file_path)
        suffix = path.suffix.lower()
        if suffix == ".csv":
            return pd.read_csv(path)
        if suffix == ".json":
            try:
                return pd.read_json(path, lines=True)
            except ValueError:
                return pd.read_json(path)
        return pd.read_parquet(path)

    def transform_load_context(self, file_path: str) -> str:
        frame = self.read_frame(file_path)
        return f"Columns: {list(frame.columns)}\nRows: {len(frame)}\nSample:\n{frame.head(5).to_string(index=False)}"

    def execute_code(self, code: str, frame: pd.DataFrame, output_path: str | None = None) -> str:
        """Run generated analysis with a preloaded dataframe and bounded output location."""
        logical_output = None
        temporary_output = None
        if output_path is not None:
            try:
                if self.uses_remote_storage:
                    logical_output = NeonFileStorage._data_key(output_path)
                else:
                    logical_output = self._resolve_output_path(output_path).relative_to(self.ROOT).as_posix()
            except Exception as exc:
                return f"Failed to execute code: invalid output path: {exc}"
        if self.uses_remote_storage:
            suffix = Path(logical_output or "analysis.csv").suffix or ".csv"
            handle = tempfile.NamedTemporaryFile(prefix="etl-output-", suffix=suffix, delete=False)
            output = Path(handle.name)
            handle.close()
            temporary_output = output
        else:
            output = self._resolve_output_path(output_path or (self.DATA_DIR / "extract" / "analysis-output.csv"))
        try:
            tree = ast.parse(code, mode="exec")
            forbidden = {"__", "to_pickle", "to_sql", "to_csv", "to_json", "to_parquet", "to_excel", "to_feather", "to_hdf"}
            safe_dataframe_methods = {"head", "tail", "describe", "info", "groupby", "agg", "aggregate", "mean", "sum", "count", "min", "max", "median", "nunique", "unique", "value_counts", "sort_values", "sort_index", "nlargest", "nsmallest", "isin", "isna", "notna", "fillna", "dropna", "astype", "round", "loc", "iloc", "reset_index", "rename", "select_dtypes", "to_string", "to_dict"}
            if output_path is not None:
                safe_dataframe_methods |= {"to_csv", "to_json", "to_parquet"}
            for node in ast.walk(tree):
                if isinstance(node, (ast.Import, ast.ImportFrom, ast.Lambda, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                    raise ValueError("imports and definitions are not allowed")
                if isinstance(node, ast.Name) and node.id.startswith("_"):
                    raise ValueError("private names are not allowed")
                if isinstance(node, ast.Attribute) and (node.attr.startswith("_") or (output_path is None and node.attr in forbidden)):
                    raise ValueError("private or file-writing attributes are not allowed")
                if isinstance(node, ast.Call):
                    if isinstance(node.func, ast.Name) and node.func.id not in {"len", "min", "max", "sum", "sorted", "list", "dict", "str", "int", "float", "round", "enumerate", "print"}:
                        raise ValueError("function call is not allowed")
                    if isinstance(node.func, ast.Attribute) and node.func.attr not in safe_dataframe_methods | {"to_datetime"}:
                        raise ValueError("dataframe method is not allowed")
                    if not isinstance(node.func, (ast.Name, ast.Attribute)):
                        raise ValueError("dynamic calls are not allowed")
        except Exception as exc:
            return f"Failed to execute code: {exc}"
        safe_builtins = {"print": print, "len": len, "range": range, "min": min, "max": max,
                         "sum": sum, "sorted": sorted, "list": list, "dict": dict, "str": str,
                         "int": int, "float": float, "round": round, "enumerate": enumerate}
        namespace = {"__builtins__": safe_builtins, "pd": pd, "df": frame.copy(), "output_path": str(output)}
        try:
            exec(compile(code, "<etl-analysis>", "exec"), namespace, namespace)
            if output_path is not None:
                if not output.is_file():
                    return "Failed to execute code: the requested output file was not created."
                if self.uses_remote_storage:
                    NeonFileStorage.write_file(
                        logical_output,
                        output.read_bytes(),
                        mimetypes.guess_type(logical_output)[0],
                    )
                saved_path = logical_output if self.uses_remote_storage else output_path
                loaded_table, loaded_rows = persist_dataframe(saved_path, self.read_frame(saved_path))
            result = namespace.get("result")
            if isinstance(result, pd.DataFrame):
                summary = result.head(100).to_string(index=False)
                if output_path is not None:
                    return f"Loaded {loaded_rows} rows into SQL table '{loaded_table}'.\n{summary}"
                return summary
            if result is not None:
                summary = str(result)[:10000]
                if output_path is not None:
                    return f"Loaded {loaded_rows} rows into SQL table '{loaded_table}'.\n{summary}"
                return summary
            if output_path is not None:
                return f"Code executed successfully. Loaded {loaded_rows} rows into SQL table '{loaded_table}'."
            return "Code executed successfully."
        except Exception as exc:
            return f"Failed to execute code: {exc}"
        finally:
            if temporary_output is not None:
                temporary_output.unlink(missing_ok=True)

    def _resolve_output_path(self, output_path: str | Path) -> Path:
        output = Path(output_path)
        if not output.is_absolute():
            output = self.ROOT / output
        output = output.resolve()
        if self.DATA_DIR.resolve() not in output.parents or output.suffix.lower() not in {".csv", ".json", ".parquet"}:
            raise ValueError("output must be a CSV, JSON, or Parquet file under data/.")
        return output
