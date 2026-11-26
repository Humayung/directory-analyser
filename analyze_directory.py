#!/usr/bin/env python3
"""Compatibility entry point for Disk Analyzer."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from disk_analyzer.analyzer import Analyzer
from disk_analyzer.classification import file_extension
from disk_analyzer.cli import main
from disk_analyzer.insights import generate_insights
from disk_analyzer.report import write_html
from disk_analyzer.scanner import ScanState, scan_directory


def get_file_extension(filepath: str) -> str:
    """Compatibility helper using the original `no_extension` sentinel."""
    extension = file_extension(Path(filepath).name)
    return "no_extension" if extension == "(no extension)" else extension


def analyze_directory(directory_path: str, show_progress: bool = True) -> dict[str, Any]:
    """Retain the original importable entry point while returning the richer v2 schema."""
    analyzer = Analyzer()
    def progress(state: ScanState, current: str) -> None:
        print(f"\rScanned {state.files_seen:,} files · {state.directories_seen:,} directories · {current[:80]:<80}", end="", flush=True)
    state = scan_directory(directory_path, analyzer.add_directory, analyzer.add_file, on_progress=progress if show_progress else None)
    if show_progress:
        print()
    analysis = analyzer.finalize(state)
    analysis["insights"] = generate_insights(analysis)
    return analysis


def generate_html_with_data(html_template_path: str, json_data: dict[str, Any], output_html_path: str) -> str:
    """Compatibility wrapper around safe standalone HTML generation."""
    return str(write_html(json_data, output_html_path, html_template_path))


if __name__ == "__main__":
    raise SystemExit(main())
