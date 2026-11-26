"""Extension based file classification. No file contents are inspected."""

from __future__ import annotations

from pathlib import PurePath
from collections.abc import Mapping, Set

CATEGORY_EXTENSIONS: dict[str, set[str]] = {
    "Images": {"jpg", "jpeg", "png", "gif", "webp", "heic", "heif", "tif", "tiff", "bmp", "svg", "ico", "raw", "cr2", "nef", "arw", "dng", "psd", "ai", "eps"},
    "Video": {"mp4", "m4v", "mov", "mkv", "avi", "wmv", "webm", "mpg", "mpeg", "m2ts", "mts", "3gp", "vob", "flv"},
    "Audio": {"mp3", "m4a", "aac", "wav", "flac", "ogg", "opus", "aiff", "aif", "wma", "alac", "mid", "midi"},
    "Documents": {"pdf", "doc", "docx", "odt", "rtf", "txt", "md", "pages", "xls", "xlsx", "ods", "csv", "ppt", "pptx", "odp", "key", "tex", "epub"},
    "Archives": {"zip", "tar", "gz", "bz2", "xz", "7z", "rar", "zst", "lz", "lz4", "tgz", "dmg", "iso", "cab"},
    "Executables": {"exe", "msi", "app", "deb", "rpm", "apk", "ipa", "bin", "elf", "com", "wasm"},
    "Source code": {"py", "pyi", "js", "jsx", "ts", "tsx", "html", "htm", "css", "scss", "sass", "json", "xml", "yaml", "yml", "toml", "ini", "cfg", "c", "h", "cc", "cpp", "hpp", "rs", "go", "java", "kt", "swift", "rb", "php", "sh", "zsh", "sql", "ipynb", "vue", "svelte", "dart"},
    "Fonts": {"ttf", "otf", "woff", "woff2", "eot"},
    "System": {"ds_store", "sys", "dll", "so", "dylib", "framework", "cache", "log", "tmp", "lock", "plist", "dat"},
}

EXTENSION_CATEGORY = {
    extension: category
    for category, extensions in CATEGORY_EXTENSIONS.items()
    for extension in extensions
}


def file_extension(filename: str) -> str:
    """Return a lowercase suffix without a dot, or the stable `no extension` key."""
    suffix = PurePath(filename).suffix
    if not suffix or suffix == ".":
        return "(no extension)"
    return suffix[1:].casefold()


def file_category(extension: str, category_extensions: Mapping[str, Set[str]] | None = None) -> str:
    """Classify by extension only; callers may provide a complete custom mapping."""
    normalized = extension.casefold()
    if category_extensions is None:
        return EXTENSION_CATEGORY.get(normalized, "Other")
    for category, extensions in category_extensions.items():
        if normalized in extensions:
            return category
    return "Other"
