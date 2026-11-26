"""Optional content-based duplicate detection."""

from __future__ import annotations

import hashlib
import os
from collections import defaultdict
from pathlib import Path
from typing import Callable

Candidate = tuple[str, int, int, int, int | None]


def _open_candidate(root: str, relative_path: str) -> int:
    """Open a scanned path without traversing symlinked parent directories when supported."""
    parts = relative_path.split("/")
    if os.open in getattr(os, "supports_dir_fd", set()) and hasattr(os, "O_DIRECTORY"):
        directory_flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
        current_fd = os.open(root, directory_flags)
        try:
            for part in parts[:-1]:
                next_fd = os.open(part, directory_flags, dir_fd=current_fd)
                os.close(current_fd)
                current_fd = next_fd
            file_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
            return os.open(parts[-1], file_flags, dir_fd=current_fd)
        finally:
            os.close(current_fd)

    path = Path(root)
    for part in parts:
        path = path / part
        if path.is_symlink():
            raise OSError("symbolic link encountered while opening candidate")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    return os.open(path, flags)


def detect_duplicates(
    root: str,
    candidates: dict[int, list[Candidate]],
    progress: Callable[[int, int, str], None] | None = None,
    chunk_size: int = 1024 * 1024,
) -> tuple[list[dict[str, object]], int, list[dict[str, str]]]:
    """Hash same-sized, distinct-inode files and return verified content groups.

    Each candidate tuple contains relative path, device, inode, mtime_ns, and allocated bytes.
    Matching hashes are calculated from every byte. Opened file identity and metadata are
    checked before and after reading so a changing or replaced file is excluded.
    """
    size_groups = {
        size: entries for size, entries in candidates.items()
        if len({(entry[1], entry[2]) for entry in entries}) > 1
    }
    total = sum(len({(entry[1], entry[2]) for entry in entries}) for entries in size_groups.values())
    completed = 0
    errors: list[dict[str, str]] = []
    by_digest: dict[tuple[int, str], list[Candidate]] = defaultdict(list)
    root_path = Path(root)
    for size, entries in size_groups.items():
        unique: dict[tuple[int, int], Candidate] = {}
        paths_by_identity: dict[tuple[int, int], list[Candidate]] = defaultdict(list)
        for entry in entries:
            identity = (entry[1], entry[2])
            paths_by_identity[identity].append(entry)
            unique.setdefault(identity, entry)
        for identity, candidate in unique.items():
            relative, device, inode, scanned_mtime_ns, _ = candidate
            try:
                descriptor = _open_candidate(str(root_path), relative)
                try:
                    before = os.fstat(descriptor)
                    before_mtime_ns = int(getattr(before, "st_mtime_ns", before.st_mtime * 1_000_000_000))
                    if (before.st_dev, before.st_ino, before.st_size, before_mtime_ns) != (device, inode, size, scanned_mtime_ns):
                        raise OSError("file changed since scanning")
                    digest = hashlib.sha256()
                    with os.fdopen(descriptor, "rb", closefd=False) as file_handle:
                        while chunk := file_handle.read(chunk_size):
                            digest.update(chunk)
                    after = os.fstat(descriptor)
                    after_mtime_ns = int(getattr(after, "st_mtime_ns", after.st_mtime * 1_000_000_000))
                    if (after.st_dev, after.st_ino, after.st_size, after_mtime_ns) != (device, inode, size, scanned_mtime_ns):
                        raise OSError("file changed while hashing")
                    by_digest[(size, digest.hexdigest())].extend(paths_by_identity[identity])
                finally:
                    os.close(descriptor)
            except OSError as exc:
                if len(errors) < 1000:
                    errors.append({"path": relative, "error": str(exc)})
            completed += 1
            if progress is not None:
                progress(completed, total, relative)

    groups: list[dict[str, object]] = []
    for (size, digest), entries in by_digest.items():
        identities: dict[tuple[int, int], list[Candidate]] = defaultdict(list)
        for entry in entries:
            identities[(entry[1], entry[2])].append(entry)
        if len(identities) < 2:
            continue
        locations = sorted(entry[0] for entry in entries)
        allocated_by_identity = []
        for copies in identities.values():
            known = [entry[4] for entry in copies if entry[4] is not None]
            allocated_by_identity.append(known[0] if known else None)
        if all(value is not None for value in allocated_by_identity):
            potential_redundant = max(0, sum(int(value) for value in allocated_by_identity) - min(int(value) for value in allocated_by_identity))
        else:
            potential_redundant = max(0, size * (len(identities) - 1))
        groups.append({
            "sha256": digest,
            "copies": len(entries),
            "physical_copies": len(identities),
            "logical_size_bytes": size,
            "total_logical_size_bytes": size * len(entries),
            "potential_redundant_bytes": potential_redundant,
            "locations": locations,
        })
    groups.sort(key=lambda group: (-int(group["potential_redundant_bytes"]), str(group["sha256"])))
    return groups, total, errors
