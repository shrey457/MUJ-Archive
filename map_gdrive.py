#!/usr/bin/env python3
"""Map Google Drive file IDs (from `rclone lsjson`) into mujstella-archive.json.

Usage:
    rclone lsjson --recursive --files-only gdrive:MUJarchive > gdrive_map.json
    python3 map_gdrive.py gdrive_map.json [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ARCHIVE_PATH = ROOT / "mujstella-archive.json"
GDRIVE_ROOT_ID = "1tCbToSU8zWqzCGeek74uvrsro7l3hXaO"
GDRIVE_ROOT_URL = f"https://drive.google.com/drive/folders/{GDRIVE_ROOT_ID}"

UUID_RE = re.compile(
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", re.I
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("gdrive_map", type=Path, help="JSON file from `rclone lsjson --recursive --files-only`")
    parser.add_argument("--archive", type=Path, default=ARCHIVE_PATH, help="Path to mujstella-archive.json")
    parser.add_argument(
        "--manifest",
        type=Path,
        default=ROOT / ".cache" / "drive_manifest.json",
        help="Optional path->id manifest from build_drive_tree.py",
    )
    parser.add_argument("--dry-run", action="store_true", help="Report matches without writing changes")
    args = parser.parse_args()

    drive_entries = json.loads(args.gdrive_map.read_text(encoding="utf-8"))
    archive = json.loads(args.archive.read_text(encoding="utf-8"))

    # Exact path -> Drive entry map, plus id -> Drive entry via optional drive_manifest.json
    by_path: dict[str, dict] = {}
    by_id_from_manifest: dict[str, dict] = {}
    by_uuid: dict[str, dict] = {}
    by_name_size: dict[tuple[str, int], list[dict]] = defaultdict(list)
    by_name: dict[str, list[dict]] = defaultdict(list)

    for entry in drive_entries:
        if entry.get("IsDir"):
            continue
        file_id = entry.get("ID")
        name = (entry.get("Name") or "").strip()
        path = (entry.get("Path") or name).strip().replace("\\", "/")
        size = int(entry.get("Size") or 0)
        if not file_id or not name:
            continue
        by_path[path] = entry
        by_path[path.lower()] = entry
        m = UUID_RE.search(name) or UUID_RE.search(path)
        if m:
            by_uuid[m.group(1).lower()] = entry
        key_name = name.lower()
        by_name_size[(key_name, size)].append(entry)
        by_name[key_name].append(entry)

    if args.manifest and args.manifest.exists():
        manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
        for rel_path, info in manifest.items():
            fid = (info.get("id") or "").lower()
            norm = rel_path.replace("\\", "/")
            hit = by_path.get(norm) or by_path.get(norm.lower())
            if fid and hit:
                by_id_from_manifest[fid] = hit

    matched_unique: set[str] = set()
    unmatched_unique: set[str] = set()
    ambiguous_unique: set[str] = set()
    match_methods: dict[str, int] = defaultdict(int)
    samples: list[tuple[str, str, str]] = []

    for cy in archive.get("cycles", []):
        for sem in cy.get("semesters", []):
            for subj in sem.get("subjects", []):
                for res in subj.get("resources", []):
                    fid = (res.get("id") or "").lower()
                    title = (res.get("title") or "").strip()
                    key_name = title.lower()
                    size = int(res.get("size_bytes") or 0)

                    hit = None
                    method = None
                    if fid in by_id_from_manifest:
                        hit = by_id_from_manifest[fid]
                        method = "manifest"
                    elif fid in by_uuid:
                        hit = by_uuid[fid]
                        method = "uuid"
                    elif len(by_name_size.get((key_name, size), [])) == 1:
                        hit = by_name_size[(key_name, size)][0]
                        method = "name+size"
                    elif len(by_name.get(key_name, [])) == 1:
                        hit = by_name[key_name][0]
                        method = "name"
                    elif len(by_name.get(key_name, [])) > 1 or len(by_name_size.get((key_name, size), [])) > 1:
                        ambiguous_unique.add(fid)

                    if hit:
                        drive_id = hit["ID"]
                        res["drive_file_id"] = drive_id
                        res["drive_preview_url"] = f"https://drive.google.com/file/d/{drive_id}/preview"
                        res["drive_download_url"] = f"https://drive.google.com/uc?export=download&id={drive_id}"
                        if fid not in matched_unique:
                            matched_unique.add(fid)
                            match_methods[method] += 1
                            if len(samples) < 5:
                                samples.append((method, title, res["drive_preview_url"]))
                    elif res.get("drive_file_id"):
                        if fid not in matched_unique:
                            matched_unique.add(fid)
                            match_methods["existing"] += 1
                    else:
                        unmatched_unique.add(fid)

    meta = archive.setdefault("meta", {})
    meta["gdrive_root_folder_id"] = GDRIVE_ROOT_ID
    meta["gdrive_root_folder_url"] = GDRIVE_ROOT_URL
    meta["mapped_drive_files"] = len(matched_unique)

    print(f"Drive entries scanned: {len(drive_entries)}")
    print(f"Matched unique archive files: {len(matched_unique)} ({dict(match_methods)})")
    print(f"Unmatched unique archive files: {len(unmatched_unique)}")
    print(f"Ambiguous (duplicate filename in Drive): {len(ambiguous_unique)}")
    if samples:
        print("Sample matches:")
        for method, title, url in samples:
            print(f"  [{method}] {title} -> {url}")

    if args.dry_run:
        print("Dry run — archive not modified.")
        return

    args.archive.write_text(json.dumps(archive, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Updated {args.archive}")


if __name__ == "__main__":
    main()
