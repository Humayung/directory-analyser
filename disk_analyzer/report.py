"""Standalone HTML, JSON, and CSV report generation."""

from __future__ import annotations

import base64
import csv
import gzip
import io
import json
from pathlib import Path
from typing import Any


def _safe_json(data: Any) -> str:
    """Serialize JSON that is safe inside a script element, even for hostile filenames."""
    return (json.dumps(data, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
            .replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
            .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))


def _compressed_json(data: Any) -> str:
    """Return compact scan details as a browser-decompressible, safe text payload."""
    buffer = io.BytesIO()
    encoder = json.JSONEncoder(ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    with gzip.GzipFile(fileobj=buffer, mode="wb", compresslevel=9, mtime=0) as compressed:
        for fragment in encoder.iterencode(data):
            safe_fragment = (fragment.replace("<", "\\u003c").replace(">", "\\u003e")
                             .replace("&", "\\u0026").replace("\u2028", "\\u2028")
                             .replace("\u2029", "\\u2029"))
            compressed.write(safe_fragment.encode("ascii"))
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def write_json(analysis: dict[str, Any], output_path: str | Path) -> Path:
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(analysis, ensure_ascii=True, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return path


def write_html(analysis: dict[str, Any], output_path: str | Path, template_path: str | Path) -> Path:
    """Create a self-contained report with compressed details loaded on demand."""
    template_file = Path(template_path)
    template = template_file.read_text(encoding="utf-8")
    markers = (
        "__DISK_ANALYZER_DATA__",
        "__DISK_ANALYZER_FILES__",
        "__DISK_ANALYZER_DIRECTORIES__",
        "__DISK_ANALYZER_DUPLICATES__",
    )
    missing = [marker for marker in markers if marker not in template]
    if missing:
        raise ValueError(f"HTML template is missing data placeholders: {', '.join(missing)}")
    payload = dict(analysis)
    files = payload.pop("files", [])
    directories = payload.pop("directories", [])
    duplicates = payload.pop("duplicates", [])
    original_file_count = len(files)
    original_dir_count = len(directories)
    payload["report_details"] = {
        "file_rows_included": original_file_count,
        "file_rows_omitted": 0,
        "directory_rows_included": original_dir_count,
        "directory_rows_omitted": 0,
        "duplicate_groups_omitted": 0,
    }
    html = template.replace("__DISK_ANALYZER_DATA__", _safe_json(payload))
    html = html.replace("__DISK_ANALYZER_FILES__", _compressed_json(files))
    html = html.replace("__DISK_ANALYZER_DIRECTORIES__", _compressed_json(directories))
    html = html.replace("__DISK_ANALYZER_DUPLICATES__", _compressed_json(duplicates))
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html, encoding="utf-8")
    return path


def write_csv(analysis: dict[str, Any], output_base: str | Path) -> list[Path]:
    """Write file, extension, directory CSVs and a scan metadata JSON companion."""
    base = Path(output_base)
    base.parent.mkdir(parents=True, exist_ok=True)
    stem = base.stem or "disk-analysis"
    outputs: list[Path] = []

    def safe_csv_value(value: Any) -> Any:
        if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
            return "'" + value
        return value

    file_path = base.with_name(f"{stem}_files.csv")
    with file_path.open("w", newline="", encoding="utf-8-sig", errors="backslashreplace") as stream:
        writer = csv.DictWriter(stream, fieldnames=["name", "path", "extension", "category", "logical_size_bytes", "allocated_size_bytes", "modified_at", "hidden"])
        writer.writeheader()
        for row in analysis.get("files", []):
            writer.writerow({key: safe_csv_value(value) for key, value in row.items()})
    outputs.append(file_path)

    extension_path = base.with_name(f"{stem}_extensions.csv")
    with extension_path.open("w", newline="", encoding="utf-8-sig", errors="backslashreplace") as stream:
        writer = csv.DictWriter(stream, fieldnames=["extension", "count", "logical_size_bytes", "allocated_size_bytes"])
        writer.writeheader()
        writer.writerows({key: row.get(key) for key in writer.fieldnames} for row in analysis.get("extensions", []))
    outputs.append(extension_path)

    directory_path = base.with_name(f"{stem}_directories.csv")
    with directory_path.open("w", newline="", encoding="utf-8-sig", errors="backslashreplace") as stream:
        writer = csv.DictWriter(stream, fieldnames=["path", "name", "parent", "logical_size_bytes", "allocated_size_bytes", "file_count", "subdirectory_count", "category_sizes"])
        writer.writeheader()
        for row in analysis.get("directories", []):
            values = dict(row)
            values["category_sizes"] = json.dumps(values.get("category_sizes", {}), ensure_ascii=True, sort_keys=True)
            writer.writerow({key: values.get(key) for key in writer.fieldnames})
    outputs.append(directory_path)

    duplicate_path = base.with_name(f"{stem}_duplicates.csv")
    with duplicate_path.open("w", newline="", encoding="utf-8-sig", errors="backslashreplace") as stream:
        fields = ["sha256", "copies", "physical_copies", "logical_size_bytes", "total_logical_size_bytes", "potential_redundant_bytes", "locations"]
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in analysis.get("duplicates", []):
            values = dict(row)
            values["locations"] = "\n".join(str(path) for path in values.get("locations", []))
            writer.writerow({key: safe_csv_value(values.get(key)) for key in fields})
    outputs.append(duplicate_path)

    metadata_path = base.with_name(f"{stem}_scan.json")
    write_json({"scan": analysis.get("scan"), "summary": analysis.get("summary"), "file_rows_exported": len(analysis.get("files", [])), "file_records_truncated": analysis.get("scan", {}).get("file_records_truncated", False)}, metadata_path)
    outputs.append(metadata_path)
    return outputs
