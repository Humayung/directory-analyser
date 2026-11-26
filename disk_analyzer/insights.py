"""Deterministic, evidence-backed storage observations."""

from __future__ import annotations

from typing import Any


def generate_insights(analysis: dict[str, Any]) -> list[dict[str, str]]:
    summary = analysis["summary"]
    total = int(summary["total_logical_size_bytes"])
    files = int(summary["total_files"])
    findings: list[dict[str, str]] = []
    if not files:
        return [{"title": "No files found", "detail": "The selected directory contains no regular files in the portion scanned.", "kind": "neutral"}]

    categories = analysis["categories"]
    if total:
        for category in categories:
            share = int(category["logical_size_bytes"]) / total
            if share >= 0.35 and category["category"] != "Other":
                findings.append({
                    "title": f"{category['category']} account for {share:.0%} of scanned storage",
                    "detail": f"{int(category['count']):,} files use {int(category['logical_size_bytes']):,} bytes by logical size.",
                    "kind": "storage",
                })
                break

    largest = analysis["largest_files"]
    largest_bytes = sum(int(row["logical_size_bytes"]) for row in largest[:10])
    if total and largest_bytes / total >= 0.5:
        findings.append({
            "title": f"The 10 largest files use {largest_bytes / total:.0%} of scanned storage",
            "detail": f"Together they account for {largest_bytes:,} of {total:,} logical bytes.",
            "kind": "files",
        })

    directories = [row for row in analysis["directories"] if row["path"] != "."]
    if total and directories:
        largest_dirs = sorted(directories, key=lambda row: int(row["logical_size_bytes"]), reverse=True)[:3]
        if sum(int(row["logical_size_bytes"]) for row in largest_dirs) / total >= 0.7:
            names = ", ".join(f"{row['name']} ({int(row['logical_size_bytes']) / total:.0%})" for row in largest_dirs)
            findings.append({
                "title": "A few directories contain most of the scanned data",
                "detail": f"The three largest folders are {names} of logical storage.",
                "kind": "directories",
            })

    age_buckets = {row["label"]: int(row["count"]) for row in analysis["file_age_distribution"]}
    years_old = age_buckets.get("Over 3 years", 0)
    if years_old and years_old / files >= 0.4:
        findings.append({
            "title": f"{years_old:,} files have not changed in over three years",
            "detail": "Modification time is an investigation cue; it does not indicate whether a file is safe to remove.",
            "kind": "age",
        })

    duplicate_bytes = sum(int(group["potential_redundant_bytes"]) for group in analysis.get("duplicates", []))
    if duplicate_bytes:
        findings.append({
            "title": "Identical file content was found in multiple locations",
            "detail": f"The additional copies occupy up to {duplicate_bytes:,} bytes of potential redundant space; no files were changed.",
            "kind": "duplicates",
        })

    if summary["skipped_entries"]:
        findings.append({
            "title": f"{int(summary['skipped_entries']):,} entries could not be fully inspected",
            "detail": "Review the scan details for inaccessible, symbolic-link, or changing entries before treating totals as complete.",
            "kind": "warning",
        })
    if not analysis["scan"]["complete"]:
        findings.append({"title": "This scan was interrupted", "detail": "Displayed figures cover only entries visited before cancellation.", "kind": "warning"})
    if not findings:
        findings.append({
            "title": "Storage is spread across the scanned files",
            "detail": f"No category or directory passed the configured concentration checks. The scan found {files:,} files totaling {total:,} logical bytes.",
            "kind": "neutral",
        })
    return findings
