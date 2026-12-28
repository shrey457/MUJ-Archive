#!/usr/bin/env python3
"""Check MUJStella's public metadata API for new, renamed, or removed files.

Read-only metadata check — never downloads files and requires no auth token.

Usage:
    python3 check_updates.py [--report update_report.md] [--github-output PATH]
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ARCHIVE_PATH = ROOT / "mujstella-archive.json"
API_BASE = "https://api-dev.mujstella.in"
M_PREFIX = "https://mujstella.in/m/"

ROOT_IDS = [
    "8082c45a-bd52-4bdc-aade-ad703a77e02f",  # 1st Year
    "975e5a60-7a25-4653-95f2-74992b91d031",  # 2nd Year
    "fd5db4f0-97cf-4d97-940f-7afb21ba9e84",  # 3rd Year
]


def fetch_json(url: str, retries: int = 3) -> dict | None:
    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "Accept": "application/json",
                    "Origin": "https://mujstella.in",
                    "Referer": "https://mujstella.in/",
                    "User-Agent": "MUJArchive-UpdateCheck/1.0",
                },
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            last_err = exc
            time.sleep(0.5 * (attempt + 1))
        except Exception as exc:
            last_err = exc
            time.sleep(0.5 * (attempt + 1))
    raise RuntimeError(f"Failed {url}: {last_err}")


def format_size(num: int | None) -> str:
    if not isinstance(num, int) or num < 0:
        return "unknown"
    if num < 1024:
        return f"{num} B"
    if num < 1024 * 1024:
        return f"{num / 1024:.0f} KB"
    return f"{num / (1024 * 1024):.1f} MB"


def load_local_files(archive_path: Path) -> tuple[dict[str, dict], set[str]]:
    data = json.loads(archive_path.read_text(encoding="utf-8"))
    files: dict[str, dict] = {}
    section_ids: set[str] = set()
    for cy in data.get("cycles", []):
        if not cy or cy.get("id") == "other" or cy.get("year") == "Other":
            continue
        for sem in cy.get("semesters", []):
            for subj in sem.get("subjects", []):
                if subj.get("materials_section_id"):
                    section_ids.add(subj["materials_section_id"])
                if subj.get("pyqs_section_id"):
                    section_ids.add(subj["pyqs_section_id"])
                for res in subj.get("resources", []):
                    if res.get("section_id"):
                        section_ids.add(res["section_id"])
                    fid = res.get("id")
                    if fid and fid not in files:
                        files[fid] = {
                            "id": fid,
                            "title": res.get("title") or "",
                            "size_bytes": res.get("size_bytes"),
                            "section_id": res.get("section_id"),
                            "path": f"{cy.get('name', '')} / {sem.get('tag', '')} / {subj.get('name', '')}",
                        }
    return files, section_ids


def crawl_live_metadata(extra_seeds: set[str] | None = None) -> tuple[dict[str, dict], int, int]:
    seeds = set(ROOT_IDS) | set(extra_seeds or ())
    subjects_index = fetch_json(f"{API_BASE}/materials/subjects") or {}
    for info in subjects_index.values():
        sid = info.get("section_id") if isinstance(info, dict) else None
        if sid:
            seeds.add(sid)

    visited: dict[str, dict] = {}
    errors = 0
    queue = sorted(seeds)
    seen = set(queue)

    with ThreadPoolExecutor(max_workers=4) as ex:
        while queue:
            batch = queue[:32]
            queue = queue[32:]
            futures = {ex.submit(fetch_json, f"{API_BASE}/materials/sections/{sid}"): sid for sid in batch}
            for fut in as_completed(futures):
                sid = futures[fut]
                try:
                    data = fut.result()
                except Exception as exc:
                    print(f"WARN: {sid}: {exc}", file=sys.stderr)
                    errors += 1
                    continue
                if not data:
                    continue
                visited[sid] = data
                for bc in data.get("breadcrumbs") or []:
                    bid = bc.get("id")
                    if bid and bid not in seen:
                        seen.add(bid)
                        queue.append(bid)
                for ch in data.get("sections") or []:
                    cid = ch.get("id")
                    if cid and cid not in seen:
                        seen.add(cid)
                        queue.append(cid)
            time.sleep(0.08)

    live_files: dict[str, dict] = {}
    for sid, data in visited.items():
        bcs = data.get("breadcrumbs") or []
        top_title = (bcs[0].get("title") or "").strip() if bcs else ""
        # Skip the non-academic "Other" root (reporting docs, hostel checklist, etc.)
        if top_title.lower() == "other":
            continue
        crumb_path = " / ".join((bc.get("title") or "").strip() for bc in bcs if bc.get("title"))
        for f in data.get("files") or []:
            if f.get("hidden"):
                continue
            fid = f.get("id")
            if not fid or fid in live_files:
                continue
            live_files[fid] = {
                "id": fid,
                "title": f.get("title") or "",
                "size_bytes": f.get("size_bytes"),
                "mime_type": f.get("mime_type") or "",
                "section_id": sid,
                "section_url": f"{M_PREFIX}{sid}",
                "path": crumb_path or top_title or "Unknown",
            }
    return live_files, len(visited), errors


def render_report(
    added: list[dict],
    renamed: list[tuple[dict, dict]],
    removed: list[dict],
    section_count: int,
    errors: int,
) -> str:
    today = time.strftime("%Y-%m-%d", time.gmtime())
    lines = [
        f"# MUJStella Update Check ({today})",
        "",
        f"- Sections scanned: **{section_count}** (errors: **{errors}**)",
        f"- New files: **{len(added)}**",
        f"- Renamed files: **{len(renamed)}**",
        f"- No longer listed on MUJStella: **{len(removed)}** *(keep archived if already mirrored)*",
        "",
    ]

    if added:
        lines.append("## New files")
        lines.append("")
        for f in sorted(added, key=lambda x: (x["path"].lower(), x["title"].lower()))[:100]:
            lines.append(
                f"- **{f['title']}** ({format_size(f['size_bytes'])}) — {f['path']} · [open section]({f['section_url']})"
            )
        if len(added) > 100:
            lines.append(f"- ...and {len(added) - 100} more.")
        lines.append("")

    if renamed:
        lines.append("## Renamed files")
        lines.append("")
        for old, new in sorted(renamed, key=lambda pair: pair[1]["title"].lower()):
            lines.append(f"- `{old['title']}` → **{new['title']}** · [open section]({new['section_url']})")
        lines.append("")

    if removed:
        lines.append("## Removed from MUJStella")
        lines.append("")
        for f in sorted(removed, key=lambda x: (x["path"].lower(), x["title"].lower()))[:50]:
            lines.append(f"- {f['title']} — {f['path']}")
        if len(removed) > 50:
            lines.append(f"- ...and {len(removed) - 50} more.")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=ARCHIVE_PATH)
    parser.add_argument("--report", type=Path, default=None, help="Write Markdown report to this path")
    parser.add_argument("--github-output", type=Path, default=None, help="Append step outputs for GitHub Actions")
    args = parser.parse_args()

    local_files, local_section_ids = load_local_files(args.archive)
    live_files, section_count, errors = crawl_live_metadata(local_section_ids)

    added = [f for fid, f in live_files.items() if fid not in local_files]
    removed = [f for fid, f in local_files.items() if fid not in live_files]
    renamed = [
        (local_files[fid], f)
        for fid, f in live_files.items()
        if fid in local_files and local_files[fid]["title"] != f["title"]
    ]

    report = render_report(added, renamed, removed, section_count, errors)
    print(report, end="")

    if args.report:
        args.report.write_text(report, encoding="utf-8")

    has_updates = bool(added or renamed)
    if args.github_output:
        with args.github_output.open("a", encoding="utf-8") as fh:
            fh.write(f"has_updates={'true' if has_updates else 'false'}\n")
            fh.write(f"added_count={len(added)}\n")
            fh.write(f"renamed_count={len(renamed)}\n")
            fh.write(f"removed_count={len(removed)}\n")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
