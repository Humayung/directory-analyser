# Disk Analyzer

Disk Analyzer scans a local directory and creates a searchable, interactive storage report. Scanning is read-only: it does not execute, alter, or delete scanned files, and it does not follow symbolic links. Reports and exports are generated locally. The dashboard has no CDN or runtime network dependency.

## Install

Requires Python 3.10 or newer. Runtime dependencies are all from the Python standard library.

```bash
python3 -m pip install .
```

You can also run directly from a checkout without installing:

```bash
python3 analyze_directory.py --help
# or
python3 -m disk_analyzer --help
```

## Quick start

```bash
disk-analyzer ~/Downloads
```

The default report is `directory_visualization.html` in the scanned directory and opens in your browser. The HTML contains the scan data and works offline. Report generation is independent of browser opening:

```bash
disk-analyzer ~/Downloads --no-open --output ~/Reports/downloads.html
```

The scan reports its progress in the terminal. Press Ctrl+C to stop; the CLI writes a clearly marked partial report and returns exit code 130.

## CLI options

```text
disk-analyzer DIRECTORY
  --no-open                  Generate output without opening a browser
  --no-progress              Suppress progress output
  --output PATH              Output path (default: DIRECTORY/directory_visualization.html)
  --html-template PATH       Use a compatible custom HTML template
  --category-map JSON        Replace built-in extension categories from JSON
  --min-size SIZE            Initial large-file threshold (default: 100MiB)
  --duplicates               Verify same-size candidates with SHA-256
  --exclude PATTERN          Exclude a relative path or directory name; repeatable
  --format html|json|csv|all Output format (default: html)
  --version                  Print the application version
```

Sizes accept bytes or `KB`, `MB`, `GB`, `TB`, `KiB`, `MiB`, `GiB`, or `TiB`. Decimal units use powers of 1000; binary units use powers of 1024. Exclusions match a relative POSIX path or any path component name using shell-style wildcards. For example:

```bash
disk-analyzer ~/Projects \
  --exclude .git --exclude node_modules --exclude '*.cache' \
  --min-size 250MiB --duplicates --no-open --format all \
  --output ~/Reports/projects.html
```

A custom category map is a JSON object whose keys are category names and values are extension arrays. When supplied, it replaces the built-in mapping; unmatched extensions are grouped under `Other`.

```json
{
  "CAD": ["dwg", "step", "stl"],
  "Research": ["ipynb", "csv", "parquet"]
}
```

With no `--output`, generated reports go directly into the scanned directory. `--format all` creates `directory_visualization.html`, `directory_visualization.json`, and CSV companions there. Supplying `--output` places the reports at that path and uses its name as the base for companion exports. Generated report paths are excluded from later scans, so rerunning the tool does not count prior reports as scanned content.

## What's in the report

- Overview of logical file size, filesystem allocated size when available, files, directories, and skipped entries.
- File classification by extension mappings, extension storage totals, size buckets, and modification-age buckets.
- A navigable directory hierarchy with inclusive folder sizes and category composition.
- Searchable and filterable file rows with category, extension, size, and modification-time sorting.
- Largest files, with an editable size threshold; recent, oldest, and smallest files can be inspected from the File Explorer sort controls.
- Optional SHA-256 duplicate groups, locations, copy counts, and potential redundant space. Hard-linked paths are accounted for as one physical copy where the OS exposes file identity.
- Rule-based observations tied to measured counts and sizes.
- Light and dark themes, browser CSV export, and print styles.

The CLI retains every scanned file and directory row; HTML and JSON reports include all of them, and CSV file exports include every scanned file. The HTML embeds its detail data as compressed, separate sections and decompresses each section only when you open that explorer. This keeps the initial dashboard quick to load while preserving a single offline report with no sidecar files. Use a current browser with built-in gzip decompression support. No file-count limit is applied, so scan memory and report size still grow with the scanned directory. Aggregated totals and largest-file summaries use the complete scan.

Logical size is the sum of file lengths, so each hard-linked path contributes its file length. Allocated size estimates filesystem blocks, counts each hard-linked inode once, and assigns that allocation to the first encountered path; it can differ due to compression, sparse files, and filesystem behavior. If block allocation is unavailable for any file, the report labels the aggregate as unavailable rather than mixing incompatible measurements.

Modification age is only an informational clue. The application does not decide that old files are safe to remove and never deletes anything.

## Tests

Run the standard-library test suite with:

```bash
python3 -m unittest discover -s tests -v
```

Tests cover recursive scanning, Unicode and hidden names, empty files and directories, exclusions, symbolic links, scan errors and cancellation, complete file retention, content-based duplicate detection, hard links, changing files, safe offline HTML, JSON and CSV exports, and CLI output behavior.

## Project layout

```text
analyze_directory.py              Backward-compatible CLI entry point
disk_analyzer/
  analyzer.py                     Statistics aggregation and complete file details
  classification.py               Extension-to-category mapping
  cli.py                           CLI argument handling and output workflow
  duplicates.py                    Optional content hashing
  insights.py                      Rule-based observations
  report.py                        HTML, JSON, and CSV output
  scanner.py                       Safe iterative filesystem traversal
  templates/visualize_analysis.html Standalone responsive report UI
tests/test_disk_analyzer.py        Automated tests
pyproject.toml                     Install metadata and CLI entry point
```
