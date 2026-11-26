"""Filesystem traversal that never follows symbolic links or opens files for writing."""

from __future__ import annotations

import fnmatch
import os
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Mapping, Set

from .classification import file_category, file_extension


@dataclass(frozen=True, slots=True)
class FileEntry:
    path: str
    name: str
    extension: str
    category: str
    logical_size: int
    allocated_size: int | None
    modified_at: float
    modified_ns: int
    hidden: bool
    device: int
    inode: int
    link_count: int


@dataclass(slots=True)
class ScanState:
    root: str
    started_at: float
    completed_at: float = 0.0
    files_seen: int = 0
    directories_seen: int = 0
    skipped_entries: int = 0
    error_count: int = 0
    excluded_directories: int = 0
    excluded_entries: int = 0
    errors: list[dict[str, str]] | None = None
    complete: bool = True
    cancelled: bool = False

    def __post_init__(self) -> None:
        if self.errors is None:
            self.errors = []


def _matches_exclude(relative_path: str, patterns: Iterable[str]) -> bool:
    name = relative_path.rsplit("/", 1)[-1]
    return any(fnmatch.fnmatchcase(relative_path, pattern) or fnmatch.fnmatchcase(name, pattern) for pattern in patterns)


def scan_directory(
    root: str | Path,
    on_directory: Callable[[str], None],
    on_file: Callable[[FileEntry], None],
    on_progress: Callable[[ScanState, str], None] | None = None,
    exclude: Iterable[str] = (),
    progress_interval: float = 0.2,
    category_extensions: Mapping[str, Set[str]] | None = None,
) -> ScanState:
    """Walk `root` iteratively, reporting files and directories to callbacks.

    The root itself may not be a symlink. Child symlinks and special files are skipped.
    Exclusions match either a relative POSIX path or a path component name.
    """
    root_path = Path(os.path.abspath(os.fspath(root)))
    try:
        root_stat = root_path.lstat()
    except OSError as exc:
        raise ValueError(f"Cannot access scan root: {exc}") from exc
    if not stat.S_ISDIR(root_stat.st_mode):
        raise ValueError(f"{str(root_path)!r} is not a readable directory (symbolic-link roots are not followed)")

    patterns = tuple(exclude)
    state = ScanState(root=str(root_path), started_at=time.time())
    last_progress = 0.0
    use_directory_fds = (
        os.scandir in getattr(os, "supports_fd", set())
        and os.open in getattr(os, "supports_dir_fd", set())
        and hasattr(os, "O_DIRECTORY")
        and hasattr(os, "O_NOFOLLOW")
    )

    def record_error(path: str, exc: OSError) -> None:
        state.skipped_entries += 1
        state.error_count += 1
        state.complete = False
        if state.errors is not None and len(state.errors) < 1000:
            state.errors.append({"path": path, "error": str(exc)})

    on_directory(".")
    state.directories_seen = 1
    root_fd: int | None = None
    if use_directory_fds:
        try:
            root_fd = os.open(root_path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError as exc:
            record_error(str(root_path), exc)
            state.completed_at = time.time()
            return state
    stack: list[tuple[Path, str, int | None]] = [(root_path, ".", root_fd)]

    try:
        while stack:
            directory, relative_dir, directory_fd = stack.pop()
            try:
                with os.scandir(directory_fd if directory_fd is not None else directory) as iterator:
                    for entry in iterator:
                        relative = entry.name if relative_dir == "." else f"{relative_dir}/{entry.name}"
                        child_path = directory / entry.name
                        try:
                            if entry.is_symlink():
                                state.skipped_entries += 1
                                continue
                            excluded = _matches_exclude(relative, patterns)
                            if entry.is_dir(follow_symlinks=False):
                                if excluded:
                                    state.excluded_directories += 1
                                    continue
                                child_fd = None
                                if directory_fd is not None:
                                    child_fd = os.open(entry.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory_fd)
                                try:
                                    on_directory(relative)
                                except BaseException:
                                    if child_fd is not None:
                                        os.close(child_fd)
                                    raise
                                state.directories_seen += 1
                                stack.append((child_path, relative, child_fd))
                            elif entry.is_file(follow_symlinks=False):
                                if excluded:
                                    state.excluded_entries += 1
                                    continue
                                info = entry.stat(follow_symlinks=False)
                                if not stat.S_ISREG(info.st_mode):
                                    record_error(str(child_path), OSError("entry changed during scan"))
                                    continue
                                blocks = getattr(info, "st_blocks", None)
                                allocated_size = int(blocks * 512) if blocks is not None else None
                                extension = file_extension(entry.name)
                                on_file(FileEntry(
                                    path=relative,
                                    name=entry.name,
                                    extension=extension,
                                    category=file_category(extension, category_extensions),
                                    logical_size=int(info.st_size),
                                    allocated_size=allocated_size,
                                    modified_at=float(info.st_mtime),
                                    modified_ns=int(getattr(info, "st_mtime_ns", int(info.st_mtime * 1_000_000_000))),
                                    hidden=entry.name.startswith("."),
                                    device=int(info.st_dev),
                                    inode=int(info.st_ino),
                                    link_count=int(info.st_nlink),
                                ))
                                state.files_seen += 1
                            else:
                                # Sockets, devices, FIFOs, and other non-regular entries are not file data.
                                if excluded:
                                    state.excluded_entries += 1
                                else:
                                    state.skipped_entries += 1
                        except OSError as exc:
                            record_error(str(child_path), exc)
                        now = time.monotonic()
                        if on_progress is not None and now - last_progress >= progress_interval:
                            on_progress(state, relative)
                            last_progress = now
            except OSError as exc:
                record_error(str(directory), exc)
            finally:
                if directory_fd is not None:
                    os.close(directory_fd)
    except KeyboardInterrupt:
        state.complete = False
        state.cancelled = True
    finally:
        for _, _, pending_fd in stack:
            if pending_fd is not None:
                try:
                    os.close(pending_fd)
                except OSError:
                    pass

    state.completed_at = time.time()
    if on_progress is not None:
        try:
            on_progress(state, "")
        except KeyboardInterrupt:
            state.complete = False
            state.cancelled = True
    return state
