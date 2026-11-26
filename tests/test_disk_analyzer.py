from __future__ import annotations

import base64
import csv
import gzip
import json
import os
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from disk_analyzer.analyzer import Analyzer
from disk_analyzer.cli import main, parse_size
from disk_analyzer.duplicates import detect_duplicates
from disk_analyzer.insights import generate_insights
from disk_analyzer.report import write_csv, write_html, write_json
from disk_analyzer.scanner import scan_directory


def embedded_payload(html: str, key: str) -> bytes:
    match = re.search(rf'<script type="application/octet-stream" id="analysis-{key}">([A-Za-z0-9+/=]*)</script>', html)
    if match is None:
        raise AssertionError(f"missing embedded {key} payload")
    return gzip.decompress(base64.b64decode(match.group(1)))


def embedded_details(html: str, key: str) -> list[dict]:
    return json.loads(embedded_payload(html, key))


class ScannerAnalyzerTests(unittest.TestCase):
    def analyze(self, root: Path, *, limit: int | None = None, exclude: tuple[str, ...] = ()) -> dict:
        analyzer = Analyzer(max_file_records=limit, min_large_file_bytes=0)
        scan = scan_directory(root, analyzer.add_directory, analyzer.add_file, exclude=exclude)
        result = analyzer.finalize(scan)
        result["insights"] = generate_insights(result)
        return result

    def test_recursive_counts_categories_unicode_hidden_empty_and_directories(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "nested").mkdir()
            (root / "empty-folder").mkdir()
            (root / "nested" / "café.TXT").write_bytes(b"hello")
            (root / ".hidden").write_bytes(b"x")
            (root / "blank").write_bytes(b"")
            result = self.analyze(root)
            summary = result["summary"]
            self.assertEqual(summary["total_files"], 3)
            self.assertEqual(summary["total_directories"], 3)  # includes scan root
            self.assertEqual(summary["total_logical_size_bytes"], 6)
            self.assertEqual(summary["empty_files"], 1)
            self.assertEqual(summary["hidden_files"], 1)
            self.assertEqual(summary["files_without_extension"], 2)
            self.assertEqual(summary["empty_directories"], 1)
            self.assertEqual({row["extension"] for row in result["extensions"]}, {"txt", "(no extension)"})
            nested = next(row for row in result["directories"] if row["path"] == "nested")
            self.assertEqual(nested["logical_size_bytes"], 5)
            self.assertEqual(nested["file_count"], 1)
            root_row = next(row for row in result["directories"] if row["path"] == ".")
            self.assertIsNone(root_row["parent"])

    def test_symlinks_are_not_followed_and_exclusions_apply_to_files_and_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            outside = root.parent / f"{root.name}-outside"
            outside.write_text("outside", encoding="utf-8")
            (root / "skip.txt").write_text("skip", encoding="utf-8")
            (root / "ignored").mkdir()
            (root / "ignored" / "data.bin").write_bytes(b"not scanned")
            try:
                (root / "link").symlink_to(outside)
                (root / "broken-link").symlink_to(root / "missing")
            except (OSError, NotImplementedError):
                self.skipTest("symbolic links are unavailable")
            result = self.analyze(root, exclude=("skip.txt", "ignored"))
            self.assertEqual(result["summary"]["total_files"], 0)
            self.assertEqual(result["summary"]["excluded_entries"], 1)
            self.assertEqual(result["summary"]["excluded_directories"], 1)
            self.assertEqual(result["summary"]["skipped_entries"], 2)
            self.assertTrue(result["scan"]["complete"])
            outside.unlink(missing_ok=True)

    def test_directory_read_error_marks_scan_incomplete(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            blocked = root / "blocked"
            blocked.mkdir()
            real_scandir = os.scandir

            def failing_scandir(path):
                if os.fspath(path) == str(blocked):
                    raise PermissionError("test permission failure")
                return real_scandir(path)

            analyzer = Analyzer()
            with mock.patch("disk_analyzer.scanner.os.scandir", side_effect=failing_scandir):
                scan = scan_directory(root, analyzer.add_directory, analyzer.add_file)
            result = analyzer.finalize(scan)
            self.assertFalse(scan.complete)
            self.assertEqual(result["scan"]["error_count"], 1)
            self.assertIn("test permission failure", result["scan"]["error_samples"][0]["error"])

    def test_cancelled_progress_returns_partial_state(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "one").write_text("one", encoding="utf-8")
            analyzer = Analyzer()

            def interrupt_once(state, current):
                if state.files_seen:
                    raise KeyboardInterrupt

            scan = scan_directory(root, analyzer.add_directory, analyzer.add_file, on_progress=interrupt_once, progress_interval=0)
            result = analyzer.finalize(scan)
            self.assertTrue(scan.cancelled)
            self.assertFalse(result["scan"]["complete"])

    def test_record_limit_does_not_limit_aggregate_totals(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for index in range(12):
                (root / f"{index:02}.dat").write_bytes(bytes([index]))
            result = self.analyze(root, limit=4)
            self.assertEqual(result["summary"]["total_files"], 12)
            self.assertEqual(len(result["files"]), 4)
            self.assertTrue(result["scan"]["file_records_truncated"])
            self.assertEqual(result["summary"]["total_logical_size_bytes"], 12)
            self.assertEqual(len(result["largest_files"]), 12)

    def test_large_directory_is_retained_and_age_size_distributions(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for index in range(1200):
                (root / f"{index:04}.dat").write_bytes(b"x")
            old_file = root / "older.bin"
            old_file.write_bytes(b"y" * (2 * 1024**2))
            old_time = time.time() - 2 * 365 * 86400
            os.utime(old_file, (old_time, old_time))
            result = self.analyze(root)
            self.assertEqual(result["summary"]["total_files"], 1201)
            self.assertEqual(len(result["files"]), 1201)
            self.assertFalse(result["scan"]["file_records_truncated"])
            ages = {row["label"]: row["count"] for row in result["file_age_distribution"]}
            sizes = {row["label"]: row["count"] for row in result["file_size_distribution"]}
            self.assertEqual(ages["1–3 years"], 1)
            self.assertEqual(sizes["1–10 MB"], 1)
            self.assertEqual(result["smallest_files"][0]["logical_size_bytes"], 1)
            self.assertEqual(result["largest_files"][0]["logical_size_bytes"], 2 * 1024**2)


class DuplicateTests(unittest.TestCase):
    def test_content_hash_groups_different_names_and_hardlinks_but_not_same_size_content(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "a.txt").write_bytes(b"same content")
            (root / "renamed.bin").write_bytes(b"same content")
            (root / "different").write_bytes(b"evil content")
            (root / "empty-a").write_bytes(b"")
            (root / "empty-b").write_bytes(b"")
            try:
                os.link(root / "a.txt", root / "hardlink")
            except OSError:
                pass
            analyzer = Analyzer(detect_duplicates=True)
            scan = scan_directory(root, analyzer.add_directory, analyzer.add_file)
            groups, hashed, errors = detect_duplicates(scan.root, analyzer.duplicate_candidates or {})
            result = analyzer.finalize(scan)
            self.assertEqual(errors, [])
            self.assertGreaterEqual(hashed, 4)
            by_locations = {frozenset(group["locations"]): group for group in groups}
            self.assertIn(frozenset({"a.txt", "renamed.bin", "hardlink"}), by_locations)
            self.assertIn(frozenset({"empty-a", "empty-b"}), by_locations)
            group = by_locations[frozenset({"a.txt", "renamed.bin", "hardlink"})]
            self.assertEqual(group["physical_copies"], 2)
            self.assertGreater(group["potential_redundant_bytes"], 0)
            self.assertNotIn(frozenset({"a.txt", "different"}), by_locations)
            if result["summary"]["total_allocated_size_bytes"] is not None:
                allocated_by_inode = {}
                for candidates in (analyzer.duplicate_candidates or {}).values():
                    for _, device, inode, _, allocated_size in candidates:
                        allocated_by_inode.setdefault((device, inode), allocated_size or 0)
                self.assertEqual(result["summary"]["total_allocated_size_bytes"], sum(allocated_by_inode.values()))

    def test_changed_after_scan_is_not_reported_as_duplicate(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "a").write_bytes(b"match")
            (root / "b").write_bytes(b"match")
            analyzer = Analyzer(detect_duplicates=True)
            scan = scan_directory(root, analyzer.add_directory, analyzer.add_file)
            (root / "b").write_bytes(b"other")
            groups, _, errors = detect_duplicates(scan.root, analyzer.duplicate_candidates or {})
            self.assertEqual(groups, [])
            self.assertTrue(errors)

    def test_hashing_does_not_follow_replaced_parent_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "root"
            root.mkdir()
            nested = root / "nested"
            nested.mkdir()
            (nested / "a").write_bytes(b"same")
            (root / "b").write_bytes(b"same")
            outside = Path(temp) / "outside"
            outside.mkdir()
            (outside / "a").write_bytes(b"same")
            analyzer = Analyzer(detect_duplicates=True)
            scan = scan_directory(root, analyzer.add_directory, analyzer.add_file)
            nested.rename(root / "saved")
            try:
                nested.symlink_to(outside, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("symbolic links are unavailable")
            groups, _, errors = detect_duplicates(scan.root, analyzer.duplicate_candidates or {})
            self.assertEqual(groups, [])
            self.assertTrue(errors)


class ReportingCliTests(unittest.TestCase):
    def test_safe_standalone_html_json_csv_and_special_filename(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "source"
            root.mkdir()
            hostile_name = '<img src=x onerror=alert(1)>.txt'
            (root / hostile_name).write_text("payload", encoding="utf-8")
            (root / "=SUM(1,2).txt").write_text("formula", encoding="utf-8")
            analyzer = Analyzer()
            scan = scan_directory(root, analyzer.add_directory, analyzer.add_file)
            data = analyzer.finalize(scan)
            data["insights"] = generate_insights(data)
            html_path = write_html(data, Path(temp) / "report.html", Path(__file__).parents[1] / "disk_analyzer" / "templates" / "visualize_analysis.html")
            html = html_path.read_text(encoding="utf-8")
            self.assertNotIn("<img src=x onerror=alert(1)", html)
            self.assertNotIn("cdn.", html)
            self.assertIn('Storage overview', html)
            self.assertIn(b"\\u003cimg", embedded_payload(html, "files"))
            embedded_file_data = embedded_details(html, "files")
            self.assertEqual({row["name"] for row in embedded_file_data}, {hostile_name, "=SUM(1,2).txt"})
            self.assertEqual(embedded_details(html, "directories"), data["directories"])
            self.assertEqual(embedded_details(html, "duplicates"), [])
            json_path = write_json(data, Path(temp) / "report.json")
            self.assertEqual(json.loads(json_path.read_text(encoding="utf-8"))["summary"]["total_files"], 2)
            csv_paths = write_csv(data, Path(temp) / "export.csv")
            self.assertEqual(len(csv_paths), 5)
            with csv_paths[0].open(encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(len(rows), 2)
            by_name = {row["name"]: row for row in rows}
            self.assertEqual(by_name[hostile_name]["name"], hostile_name)
            self.assertEqual(by_name["'=SUM(1,2).txt"]["name"], "'=SUM(1,2).txt")

    @unittest.skipUnless(os.name == "posix", "byte-preserving POSIX filenames")
    def test_non_utf8_filename_serializes_in_all_report_formats(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "source"
            root.mkdir()
            path_bytes = os.fsencode(root) + b"/invalid-\xff.txt"
            try:
                descriptor = os.open(path_bytes, os.O_WRONLY | os.O_CREAT, 0o600)
            except OSError:
                self.skipTest("filesystem does not allow non-UTF-8 filenames")
            os.close(descriptor)
            analyzer = Analyzer()
            scan = scan_directory(root, analyzer.add_directory, analyzer.add_file)
            data = analyzer.finalize(scan)
            json_path = write_json(data, Path(temp) / "encoded.json")
            html_path = write_html(data, Path(temp) / "encoded.html", Path(__file__).parents[1] / "disk_analyzer" / "templates" / "visualize_analysis.html")
            csv_paths = write_csv(data, Path(temp) / "encoded.csv")
            self.assertEqual(json.loads(json_path.read_text(encoding="utf-8"))["summary"]["total_files"], 1)
            self.assertEqual(embedded_details(html_path.read_text(encoding="utf-8"), "files")[0]["name"], os.fsdecode(b"invalid-\xff.txt"))
            self.assertTrue(csv_paths[0].stat().st_size > 0)

    def test_no_open_still_generates_html_and_json_cli_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "input"
            root.mkdir()
            (root / "data.txt").write_text("hello", encoding="utf-8")
            output = Path(temp) / "out.html"
            with mock.patch("disk_analyzer.cli.webbrowser.open") as open_browser:
                code = main([str(root), "--no-open", "--no-progress", "--output", str(output)])
                open_browser.assert_not_called()
            self.assertEqual(code, 0)
            self.assertTrue(output.exists())
            self.assertIn("data.txt", output.read_text(encoding="utf-8"))
            json_output = Path(temp) / "out.json"
            self.assertEqual(main([str(root), "--no-open", "--no-progress", "--format", "json", "--output", str(json_output)]), 0)
            self.assertEqual(json.loads(json_output.read_text(encoding="utf-8"))["summary"]["total_files"], 1)

    def test_default_report_goes_into_scan_directory_and_is_not_rescanned(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "input"
            root.mkdir()
            (root / "data.txt").write_text("hello", encoding="utf-8")
            html_output = root / "directory_visualization.html"
            self.assertEqual(main([str(root), "--no-open", "--no-progress"]), 0)
            self.assertTrue(html_output.exists())
            embedded_file_data = embedded_details(html_output.read_text(encoding="utf-8"), "files")
            self.assertEqual([row["name"] for row in embedded_file_data], ["data.txt"])

            self.assertEqual(main([str(root), "--no-open", "--no-progress", "--format", "all"]), 0)
            json_output = root / "directory_visualization.json"
            self.assertEqual(json.loads(json_output.read_text(encoding="utf-8"))["summary"]["total_files"], 1)
            self.assertTrue((root / "directory_visualization_files.csv").exists())

    def test_custom_category_map_is_applied(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "input"
            root.mkdir()
            (root / "notes.txt").write_text("research", encoding="utf-8")
            mapping = Path(temp) / "categories.json"
            mapping.write_text(json.dumps({"Research": ["txt"]}), encoding="utf-8")
            output = Path(temp) / "categorized.json"
            code = main([str(root), "--category-map", str(mapping), "--format", "json", "--output", str(output), "--no-open", "--no-progress"])
            result = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(code, 0)
            self.assertEqual(result["categories"][0]["category"], "Research")

    def test_invalid_path_and_size_parser(self) -> None:
        self.assertEqual(parse_size("1MiB"), 1024 * 1024)
        self.assertEqual(parse_size("1.5GB"), 1_500_000_000)
        with tempfile.TemporaryDirectory() as temp:
            missing = Path(temp) / "missing"
            self.assertEqual(main([str(missing), "--no-open", "--no-progress"]), 2)


if __name__ == "__main__":
    unittest.main()
