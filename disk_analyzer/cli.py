"""Command line interface for local disk analysis."""

from __future__ import annotations

import argparse
import json
import sys
import time
import webbrowser
from pathlib import Path
from typing import Any, Sequence

from . import __version__
from .analyzer import Analyzer
from .duplicates import detect_duplicates
from .insights import generate_insights
from .report import write_csv, write_html, write_json
from .scanner import ScanState, scan_directory


def parse_size(value: str) -> int:
    """Parse a byte count, accepting B, KB/MB/GB, and KiB/MiB/GiB units."""
    text = value.strip().replace(",", "")
    units = {"": 1, "b": 1, "kb": 1000, "mb": 1000**2, "gb": 1000**3, "tb": 1000**4,
             "kib": 1024, "mib": 1024**2, "gib": 1024**3, "tib": 1024**4}
    split = 0
    while split < len(text) and (text[split].isdigit() or text[split] == "."):
        split += 1
    if split == 0:
        raise argparse.ArgumentTypeError(f"invalid size {value!r}; use a number such as 500MB or 2GiB")
    try:
        number = float(text[:split])
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid size {value!r}") from exc
    unit = text[split:].strip().casefold()
    if unit not in units or number < 0:
        raise argparse.ArgumentTypeError(f"invalid size {value!r}; supported units are B, KB, MB, GB, TB, KiB, MiB, GiB, TiB")
    return int(number * units[unit])


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="disk-analyzer",
        description="Analyze local storage and create an offline report. The scan is read-only and does not follow symbolic links.",
    )
    parser.add_argument("directory", help="directory to scan")
    parser.add_argument("--no-open", action="store_true", help="generate report files without opening a browser")
    parser.add_argument("--no-progress", action="store_true", help="suppress scan and hashing progress output")
    parser.add_argument("--output", default=None, help="output path (default: DIRECTORY/directory_visualization.html)")
    parser.add_argument("--html-template", default=None, help="override the bundled standalone HTML template")
    parser.add_argument("--category-map", default=None, metavar="JSON", help="custom extension categories from a JSON file")
    parser.add_argument("--min-size", type=parse_size, default=parse_size("100MiB"), metavar="SIZE", help="initial threshold for the largest-files view (default: 100MiB)")
    parser.add_argument("--duplicates", action="store_true", help="hash same-size candidate files to find identical content")
    parser.add_argument("--exclude", action="append", default=[], metavar="PATTERN", help="exclude a relative path or directory name; may be repeated")
    parser.add_argument("--format", choices=("html", "json", "csv", "all"), default="html", help="report output format")
    parser.add_argument("--version", action="version", version=f"disk-analyzer {__version__}")
    return parser


def _load_category_map(path: str | None) -> dict[str, set[str]] | None:
    if path is None:
        return None
    try:
        data = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot read category map: {exc}") from exc
    if not isinstance(data, dict) or not data:
        raise ValueError("category map must be a non-empty JSON object of category names to extension arrays")
    categories: dict[str, set[str]] = {}
    seen: dict[str, str] = {}
    for category, extensions in data.items():
        if not isinstance(category, str) or not category.strip() or not isinstance(extensions, list):
            raise ValueError("each category map entry must have a non-empty name and an array of extensions")
        normalized: set[str] = set()
        for extension in extensions:
            if not isinstance(extension, str) or not extension.strip():
                raise ValueError(f"extensions in category {category!r} must be non-empty strings")
            value = extension.strip().lstrip(".").casefold()
            if not value:
                raise ValueError(f"invalid empty extension in category {category!r}")
            if value in seen and seen[value] != category:
                raise ValueError(f"extension {value!r} appears in both {seen[value]!r} and {category!r}")
            seen[value] = category
            normalized.add(value)
        categories[category.strip()] = normalized
    return categories


def _progress(state: ScanState, current: str) -> None:
    elapsed = max(0.0, time.time() - state.started_at)
    location = current or "."
    print(f"\rScanned {state.files_seen:,} files · {state.directories_seen:,} directories · {state.skipped_entries:,} skipped · {elapsed:.1f}s · {location[:80]:<80}", end="", flush=True)


def _duplicate_progress(done: int, total: int, path: str) -> None:
    print(f"\rHashing {done:,}/{total:,} candidate files · {path[:85]:<85}", end="", flush=True)


def _output_paths(args: argparse.Namespace, root: Path) -> dict[str, list[Path]]:
    requested = Path(args.output).expanduser() if args.output else root / "directory_visualization.html"
    requested = requested.resolve()
    html_path = requested if requested.suffix.casefold() in (".html", ".htm") else requested.with_suffix(".html")
    json_path = requested if requested.suffix.casefold() == ".json" and args.format == "json" else requested.with_suffix(".json")
    csv_base = requested
    stem = csv_base.stem or "disk-analysis"
    csv_paths = [
        csv_base.with_name(f"{stem}_files.csv"),
        csv_base.with_name(f"{stem}_extensions.csv"),
        csv_base.with_name(f"{stem}_directories.csv"),
        csv_base.with_name(f"{stem}_duplicates.csv"),
        csv_base.with_name(f"{stem}_scan.json"),
    ]
    return {"html": [html_path], "json": [json_path], "csv": csv_paths, "csv_base": [csv_base]}


def _literal_exclude_pattern(path: str) -> str:
    """Escape glob metacharacters so a generated output excludes only itself."""
    return path.replace("[", "[[]").replace("*", "[*]").replace("?", "[?]")


def _outputs(args: argparse.Namespace, analysis: dict[str, object], paths: dict[str, list[Path]]) -> list[Path]:
    formats = ("html", "json", "csv") if args.format == "all" else (args.format,)
    generated: list[Path] = []
    for output_format in formats:
        if output_format == "html":
            output = paths["html"][0]
            template = Path(args.html_template).expanduser() if args.html_template else Path(__file__).resolve().parent / "templates" / "visualize_analysis.html"
            generated.append(write_html(analysis, output, template))
        elif output_format == "json":
            output = paths["json"][0]
            generated.append(write_json(analysis, output))
        else:
            generated.extend(write_csv(analysis, paths["csv_base"][0]))
    return generated


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    root = Path(args.directory).expanduser()
    if not root.exists():
        print(f"Error: directory {str(root)!r} does not exist.", file=sys.stderr)
        return 2
    if not root.is_dir() or root.is_symlink():
        print(f"Error: {str(root)!r} is not a directory that can be scanned without following a symbolic link.", file=sys.stderr)
        return 2
    try:
        category_extensions = _load_category_map(args.category_map)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    output_paths = _output_paths(args, root)
    excluded_outputs: list[str] = []
    root_resolved = root.resolve()
    for output in (path for key, paths in output_paths.items() if key != "csv_base" for path in paths):
        try:
            relative_output = output.relative_to(root_resolved).as_posix()
        except ValueError:
            continue
        if relative_output not in ("", "."):
            excluded_outputs.append(_literal_exclude_pattern(relative_output))

    analyzer = Analyzer(min_large_file_bytes=args.min_size, detect_duplicates=args.duplicates)
    try:
        scan = scan_directory(
            root,
            analyzer.add_directory,
            analyzer.add_file,
            on_progress=None if args.no_progress else _progress,
            exclude=(*args.exclude, *excluded_outputs),
            category_extensions=category_extensions,
        )
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    if not args.no_progress:
        print()

    duplicate_groups: list[dict[str, object]] = []
    duplicate_errors: list[dict[str, str]] = []
    duplicate_candidates = analyzer.duplicate_candidates or {}
    if args.duplicates and scan.complete:
        duplicate_groups, candidate_count, duplicate_errors = detect_duplicates(
            scan.root, duplicate_candidates, None if args.no_progress else _duplicate_progress,
        )
        if not args.no_progress:
            print()
        scan_meta = {"candidate_files_hashed": candidate_count, "duplicate_error_count": len(duplicate_errors),
                     "duplicate_errors": duplicate_errors, "duplicate_detection_complete": True}
    elif args.duplicates:
        scan_meta = {"candidate_files_hashed": 0, "duplicate_error_count": 0, "duplicate_errors": [],
                     "duplicate_detection_complete": False}
    else:
        scan_meta = {"candidate_files_hashed": 0, "duplicate_error_count": 0, "duplicate_errors": [],
                     "duplicate_detection_complete": None}

    analysis = analyzer.finalize(scan, duplicate_groups)
    analysis["scan"].update(scan_meta)
    analysis["insights"] = generate_insights(analysis)
    try:
        generated = _outputs(args, analysis, output_paths)
    except (OSError, ValueError) as exc:
        print(f"Error generating report: {exc}", file=sys.stderr)
        return 1

    if args.no_progress:
        print(json.dumps({"files": analysis["summary"]["total_files"], "directories": analysis["summary"]["total_directories"], "skipped": analysis["summary"]["skipped_entries"], "complete": scan.complete}, indent=2))
    else:
        summary = analysis["summary"]
        print(f"{'Partial scan' if not scan.complete else 'Scan complete'}: {summary['total_files']:,} files · {summary['total_directories']:,} directories · {summary['skipped_entries']:,} skipped")
        print(f"Logical size: {summary['total_logical_size_bytes']:,} bytes · scan duration {analysis['scan']['duration_seconds']:.3f}s")
        if summary["total_allocated_size_bytes"] is not None:
            print(f"Allocated size: {summary['total_allocated_size_bytes']:,} bytes")
        if args.duplicates:
            print(f"Duplicate groups: {len(duplicate_groups):,} · potential redundant space: {sum(int(group['potential_redundant_bytes']) for group in duplicate_groups):,} bytes")
        for path in generated:
            print(f"Generated: {path}")
    if not args.no_open and any(path.suffix.casefold() in (".html", ".htm") for path in generated):
        html_path = next(path for path in generated if path.suffix.casefold() in (".html", ".htm"))
        webbrowser.open(html_path.as_uri())
    return 130 if scan.cancelled else (0 if scan.complete else 1)
