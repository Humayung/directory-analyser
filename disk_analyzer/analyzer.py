"""Incremental statistics aggregation with complete file-detail retention by default."""

from __future__ import annotations

import heapq
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Any

from .scanner import FileEntry, ScanState

SIZE_BUCKETS = ((0, 0, "Empty"), (1, 1024**2, "Under 1 MB"), (1024**2, 10 * 1024**2, "1–10 MB"), (10 * 1024**2, 100 * 1024**2, "10–100 MB"), (100 * 1024**2, 1024**3, "100 MB–1 GB"), (1024**3, None, "Over 1 GB"))


def _age_bucket(modified_at: float, now: float) -> str:
    age = max(0.0, now - modified_at)
    if age <= 30 * 86400:
        return "Within 30 days"
    if age <= 90 * 86400:
        return "31–90 days"
    if age <= 365 * 86400:
        return "91 days–1 year"
    if age <= 3 * 365.25 * 86400:
        return "1–3 years"
    return "Over 3 years"


class Analyzer:
    """Accumulate exact totals and retain every file row unless explicitly capped."""

    def __init__(self, max_file_records: int | None = None, min_large_file_bytes: int = 100 * 1024**2, top_limit: int = 100, detect_duplicates: bool = False) -> None:
        if max_file_records is not None and max_file_records < 0:
            raise ValueError("max_file_records must be zero or greater")
        self.max_file_records = max_file_records
        self.min_large_file_bytes = min_large_file_bytes
        self.top_limit = top_limit
        self.files: list[dict[str, Any]] = []
        self.file_records_truncated = False
        self.extensions: dict[str, dict[str, Any]] = defaultdict(lambda: {"count": 0, "logical_size_bytes": 0, "allocated_size_bytes": 0, "categories": Counter()})
        self.categories: dict[str, dict[str, int]] = defaultdict(lambda: {"count": 0, "logical_size_bytes": 0, "allocated_size_bytes": 0})
        self.size_counts: Counter[str] = Counter()
        self.age_counts: Counter[str] = Counter()
        self.dir_nodes: dict[str, dict[str, Any]] = {}
        self.total_files = 0
        self.total_logical = 0
        self.total_allocated = 0
        self.allocated_known = 0
        self.hidden_files = 0
        self.empty_files = 0
        self.no_extension_files = 0
        self._hardlink_inodes: set[tuple[int, int]] = set()
        self._largest: list[tuple[int, int, dict[str, Any]]] = []
        self._recent: list[tuple[float, int, dict[str, Any]]] = []
        self._oldest: list[tuple[float, int, dict[str, Any]]] = []
        self._smallest: list[tuple[int, int, dict[str, Any]]] = []
        self._sequence = 0
        self._now = time.time()
        self.duplicate_candidates: dict[int, list[tuple[str, int, int, int, int | None]]] | None = defaultdict(list) if detect_duplicates else None

    def add_directory(self, relative_path: str) -> None:
        if relative_path in self.dir_nodes:
            return
        parent = None if relative_path == "." else relative_path.rpartition("/")[0] or "."
        name = "Scan root" if relative_path == "." else relative_path.rsplit("/", 1)[-1]
        self.dir_nodes[relative_path] = {
            "path": relative_path, "name": name, "parent": parent,
            "direct_logical": 0, "direct_allocated": 0, "direct_allocated_known": 0,
            "direct_files": 0, "direct_directories": 0, "children": [], "categories": Counter(),
        }
        if parent is not None and parent in self.dir_nodes:
            self.dir_nodes[parent]["direct_directories"] += 1

    def add_file(self, file: FileEntry) -> None:
        self.total_files += 1
        self.total_logical += file.logical_size
        count_allocated = True
        if file.link_count > 1:
            identity = (file.device, file.inode)
            if identity in self._hardlink_inodes:
                count_allocated = False
            else:
                self._hardlink_inodes.add(identity)
        if file.allocated_size is not None:
            if count_allocated:
                self.total_allocated += file.allocated_size
            self.allocated_known += 1
        allocated_contribution = (file.allocated_size or 0) if count_allocated else 0
        if file.hidden:
            self.hidden_files += 1
        if file.logical_size == 0:
            self.empty_files += 1
        if file.extension == "(no extension)":
            self.no_extension_files += 1
        if self.duplicate_candidates is not None:
            self.duplicate_candidates[file.logical_size].append((file.path, file.device, file.inode, file.modified_ns, file.allocated_size))

        ext = self.extensions[file.extension]
        ext["count"] += 1
        ext["logical_size_bytes"] += file.logical_size
        ext["allocated_size_bytes"] += allocated_contribution
        ext["categories"][file.category] += 1
        cat = self.categories[file.category]
        cat["count"] += 1
        cat["logical_size_bytes"] += file.logical_size
        cat["allocated_size_bytes"] += allocated_contribution
        if file.logical_size == 0:
            size_label = "Empty"
        else:
            size_label = next(label for lower, upper, label in SIZE_BUCKETS[1:] if file.logical_size >= lower and (upper is None or file.logical_size < upper))
        self.size_counts[size_label] += 1
        self.age_counts[_age_bucket(file.modified_at, self._now)] += 1

        parent = file.path.rpartition("/")[0] or "."
        if parent in self.dir_nodes:
            node = self.dir_nodes[parent]
            node["direct_logical"] += file.logical_size
            node["direct_allocated"] += allocated_contribution
            node["direct_allocated_known"] += file.allocated_size is not None
            node["direct_files"] += 1
            node["categories"][file.category] += file.logical_size

        row = {
            "path": file.path, "name": file.name, "extension": file.extension,
            "category": file.category, "logical_size_bytes": file.logical_size,
            "allocated_size_bytes": file.allocated_size,
            "modified_at": datetime.fromtimestamp(file.modified_at, timezone.utc).isoformat(),
            "hidden": file.hidden,
        }
        self._sequence += 1
        if self.max_file_records is None or len(self.files) < self.max_file_records:
            self.files.append(row)
        else:
            self.file_records_truncated = True
        heapq.heappush(self._largest, (file.logical_size, self._sequence, row))
        if len(self._largest) > self.top_limit:
            heapq.heappop(self._largest)
        heapq.heappush(self._recent, (file.modified_at, self._sequence, row))
        if len(self._recent) > self.top_limit:
            heapq.heappop(self._recent)
        heapq.heappush(self._oldest, (-file.modified_at, self._sequence, row))
        if len(self._oldest) > self.top_limit:
            heapq.heappop(self._oldest)
        heapq.heappush(self._smallest, (-file.logical_size, self._sequence, row))
        if len(self._smallest) > self.top_limit:
            heapq.heappop(self._smallest)

    def finalize(self, scan: ScanState, duplicate_groups: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        directories: list[dict[str, Any]] = []
        empty_directories = 0
        for path in sorted(self.dir_nodes, key=lambda p: (p != ".", p.count("/")), reverse=True):
            node = self.dir_nodes[path]
            parent_path = node["parent"]
            if path != "." and parent_path in self.dir_nodes:
                parent = self.dir_nodes[parent_path]
                parent["direct_logical"] += node["direct_logical"]
                parent["direct_allocated"] += node["direct_allocated"]
                parent["direct_allocated_known"] += node["direct_allocated_known"]
                parent["direct_files"] += node["direct_files"]
                parent["categories"].update(node["categories"])
            if node["direct_files"] == 0 and node["direct_directories"] == 0:
                empty_directories += 1
            categories = {key: value for key, value in sorted(node["categories"].items())}
            directories.append({
                "path": path, "name": node["name"], "parent": parent_path,
                "logical_size_bytes": node["direct_logical"],
                "allocated_size_bytes": node["direct_allocated"] if node["direct_allocated_known"] == node["direct_files"] else None,
                "file_count": node["direct_files"], "subdirectory_count": node["direct_directories"],
                "category_sizes": categories,
            })
        directories.sort(key=lambda row: (row["path"].count("/"), row["path"].casefold()))
        extensions = []
        for name, values in self.extensions.items():
            extensions.append({
                "extension": name, "count": values["count"],
                "logical_size_bytes": values["logical_size_bytes"],
                "allocated_size_bytes": values["allocated_size_bytes"] if self.allocated_known == self.total_files else None,
                "categories": dict(values["categories"]),
            })
        extensions.sort(key=lambda row: (-row["logical_size_bytes"], row["extension"]))
        categories = [{"category": name, **values} for name, values in self.categories.items()]
        categories.sort(key=lambda row: (-row["logical_size_bytes"], row["category"]))
        duration = max(0.0, scan.completed_at - scan.started_at)
        summary = {
            "total_files": self.total_files,
            "total_directories": scan.directories_seen,
            "total_logical_size_bytes": self.total_logical,
            "total_allocated_size_bytes": self.total_allocated if self.allocated_known == self.total_files else None,
            "unique_extensions": len(self.extensions), "file_categories": len(self.categories),
            "hidden_files": self.hidden_files, "empty_files": self.empty_files,
            "empty_directories": empty_directories, "files_without_extension": self.no_extension_files,
            "skipped_entries": scan.skipped_entries,
            "excluded_entries": scan.excluded_entries, "excluded_directories": scan.excluded_directories,
        }
        meta = {
            "root": scan.root,
            "started_at": datetime.fromtimestamp(scan.started_at, timezone.utc).isoformat(),
            "completed_at": datetime.fromtimestamp(scan.completed_at, timezone.utc).isoformat(),
            "duration_seconds": round(duration, 3), "complete": scan.complete,
            "cancelled": scan.cancelled, "error_count": scan.error_count,
            "skipped_entries": scan.skipped_entries,
            "error_samples": scan.errors or [], "error_samples_truncated": scan.skipped_entries > len(scan.errors or []),
            "excluded_directories": scan.excluded_directories,
            "excluded_entries": scan.excluded_entries,
            "file_records_limit": self.max_file_records,
            "file_records_truncated": self.file_records_truncated,
            "min_large_file_bytes": self.min_large_file_bytes,
            "allocated_size_available": self.allocated_known == self.total_files,
        }
        result: dict[str, Any] = {
            "schema_version": 2, "scan": meta, "summary": summary,
            "extensions": extensions, "categories": categories, "directories": directories,
            "files": self.files, "file_size_distribution": self._distribution(self.size_counts, [label for _, _, label in SIZE_BUCKETS]),
            "file_age_distribution": self._distribution(self.age_counts, ["Within 30 days", "31–90 days", "91 days–1 year", "1–3 years", "Over 3 years"]),
            "largest_files": [row for _, _, row in sorted(self._largest, reverse=True)],
            "recent_files": [row for _, _, row in sorted(self._recent, reverse=True)],
            "oldest_files": [row for _, _, row in sorted(self._oldest)],
            "smallest_files": [row for _, _, row in sorted(self._smallest, reverse=True)],
            "duplicates": duplicate_groups or [],
        }
        return result

    @staticmethod
    def _distribution(counts: Counter[str], labels: list[str]) -> list[dict[str, Any]]:
        return [{"label": label, "count": counts.get(label, 0)} for label in labels]
