#!/usr/bin/env python3
"""Sync tasks from a Miro board into a Smartsheet sheet shown as a Gantt chart.

Each Miro card (and each dated sticky note) becomes a Smartsheet row with a
start and end date. Frames on the board become parent "phase" rows, with
their tasks indented beneath them. Rows are matched by a hidden "Miro ID"
column, so re-running the sync updates rows instead of duplicating them.

Settings come from environment variables (see README.md).

Usage:
    python sync.py               # read Miro, update Smartsheet
    python sync.py --dry-run     # show what would change, write nothing
    python sync.py --dry-run --miro-json sample/miro_items.json
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import time
from datetime import date
from urllib.parse import quote

import requests

MIRO_API = "https://api.miro.com/v2"
SMARTSHEET_API = "https://api.smartsheet.com/2.0"

# Prefixes keep Miro's long numeric ids as text, so Smartsheet never rounds them.
TASK_KEY = "miro:"
PHASE_KEY = "miro-frame:"


# ---------------------------------------------------------------- settings

def setting(name: str, default: str | None = None, required: bool = False) -> str | None:
    value = os.environ.get(name, "").strip()
    if not value:
        if required:
            sys.exit(f"Missing setting {name}. Add it as a GitHub secret or variable (see README.md).")
        return default
    return value


def flag(name: str, default: bool) -> bool:
    value = setting(name)
    if value is None:
        return default
    return value.lower() in ("1", "true", "yes", "on")


COLUMN_SETTINGS = {
    "name": ("COL_TASK", "Task Name"),
    "start": ("COL_START", "Start Date"),
    "end": ("COL_END", "End Date"),
    "assignee": ("COL_ASSIGNEE", "Assigned To"),
    "phase": ("COL_PHASE", "Phase"),
    "miro_id": ("COL_MIRO_ID", "Miro ID"),
}
REQUIRED_COLUMNS = ("name", "start", "end", "miro_id")


# ---------------------------------------------------------------- HTTP

class ApiError(Exception):
    pass


class Api:
    def __init__(self, base: str, token: str):
        self.base = base
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        })

    def call(self, method: str, path: str, **kwargs):
        for attempt in range(6):
            response = self.session.request(method, self.base + path, timeout=60, **kwargs)
            if response.status_code == 429 or response.status_code >= 500:
                retry_after = response.headers.get("Retry-After", "")
                wait = int(retry_after) if retry_after.isdigit() else 2 ** attempt
                time.sleep(min(wait, 60))
                continue
            if not response.ok:
                raise ApiError(f"{method} {path} returned {response.status_code}: {response.text[:500]}")
            return response.json() if response.content else {}
        raise ApiError(f"{method} {path} kept failing after retries.")


# ---------------------------------------------------------------- Miro

def read_miro(api: Api, board_id: str, item_types: list[str]) -> tuple[list[dict], dict[str, str]]:
    board = quote(board_id, safe="")
    items: list[dict] = []
    for item_type in dict.fromkeys(item_types + ["frame"]):
        cursor = None
        while True:
            params = {"limit": 50, "type": item_type}
            if cursor:
                params["cursor"] = cursor
            page = api.call("GET", f"/boards/{board}/items", params=params)
            items.extend(page.get("data", []))
            cursor = page.get("cursor")
            if not cursor:
                break

    members: dict[str, str] = {}
    try:
        offset = 0
        while True:
            page = api.call("GET", f"/boards/{board}/members", params={"limit": 50, "offset": offset})
            data = page.get("data", [])
            for member in data:
                members[str(member.get("id"))] = member.get("name") or ""
            offset += len(data)
            if not data or offset >= page.get("total", 0):
                break
    except ApiError as err:
        print(f"Note: could not read board members, so 'Assigned To' stays empty. ({err})")
    return items, members


TAG = re.compile(r"<[^>]+>")
ISO_DATE = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")
NUM_DATE = re.compile(r"\b(\d{1,2})[/.](\d{1,2})[/.](\d{4})\b")
DATE_RANGE_SEP = re.compile(r"^[\s\-–—:|>→]+|[\s\-–—:|>→]+$")


def clean(text: str) -> str:
    text = TAG.sub(" ", text or "")
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def make_date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def dates_in(text: str, order: str) -> list[date]:
    found: list[tuple[int, date]] = []
    for m in ISO_DATE.finditer(text):
        d = make_date(int(m[1]), int(m[2]), int(m[3]))
        if d:
            found.append((m.start(), d))
    for m in NUM_DATE.finditer(text):
        a, b, year = int(m[1]), int(m[2]), int(m[3])
        day, month = (a, b) if order == "DMY" else (b, a)
        d = make_date(year, month, day)
        if d:
            found.append((m.start(), d))
    return [d for _, d in sorted(found, key=lambda pair: pair[0])]


def field_date(value) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def build_tasks(items: list[dict], members: dict[str, str], date_order: str,
                include_undated_cards: bool) -> list[dict]:
    frames = {
        str(item["id"]): clean((item.get("data") or {}).get("title", "")) or "Untitled frame"
        for item in items if item.get("type") == "frame"
    }
    tasks = []
    for item in items:
        kind = item.get("type")
        if kind == "frame":
            continue
        data = item.get("data") or {}
        title = clean(data.get("title") or data.get("content") or "")
        description = clean(data.get("description") or "")

        start = field_date(data.get("startDate"))
        end = field_date(data.get("dueDate"))
        if not (start or end):
            found = dates_in(f"{title} {description}", date_order)
            if found:
                start, end = found[0], found[-1]
        if not (start or end) and not (kind == "card" and include_undated_cards):
            continue
        start = start or end
        end = end or start
        if start and end and end < start:
            start, end = end, start

        name = ISO_DATE.sub("", NUM_DATE.sub("", title))
        name = DATE_RANGE_SEP.sub("", name).strip() or title or "Untitled task"

        parent_id = str((item.get("parent") or {}).get("id") or "")
        assignee_id = str(data.get("assigneeId") or "")
        tasks.append({
            "key": TASK_KEY + str(item["id"]),
            "name": name[:4000],
            "start": start,
            "end": end,
            "phase_key": PHASE_KEY + parent_id if parent_id in frames else None,
            "phase": frames.get(parent_id),
            "assignee": members.get(assignee_id) if assignee_id else None,
        })
    tasks.sort(key=lambda t: (t["start"] or date.max, t["name"].lower()))
    return tasks


# ---------------------------------------------------------------- Smartsheet

def chunks(rows: list, size: int):
    for i in range(0, len(rows), size):
        yield rows[i:i + size]


def same(column: dict, current, wanted) -> bool:
    if wanted is None or wanted == "":
        return current in (None, "")
    if column.get("type") in ("DATE", "ABSTRACT_DATETIME", "DATETIME"):
        return str(current or "")[:10] == str(wanted)
    return str(current if current is not None else "") == str(wanted)


class SheetSync:
    def __init__(self, api: Api | None, sheet_id: str, dry_run: bool):
        self.api = api
        self.sheet_id = sheet_id
        self.dry_run = dry_run
        self.counts = {"added": 0, "updated": 0, "deleted": 0, "unchanged": 0}

    def load(self):
        sheet = self.api.call("GET", f"/sheets/{self.sheet_id}")
        by_title = {c["title"].strip().lower(): c for c in sheet.get("columns", [])}
        self.cols = {}
        titles = {}
        for key, (env_name, default_title) in COLUMN_SETTINGS.items():
            titles[key] = setting(env_name, default_title)
            self.cols[key] = by_title.get(titles[key].lower())
        missing = [f"'{titles[k]}'" for k in REQUIRED_COLUMNS if self.cols[k] is None]
        if missing:
            found = ", ".join(c["title"] for c in sheet.get("columns", []))
            raise ApiError(f"Sheet '{sheet.get('name')}' has no column named {', '.join(missing)}. Columns found: {found}.")
        if not self.cols["name"].get("primary"):
            print(f"Note: '{self.cols['name']['title']}' is not the primary column, so the Gantt bars "
                  "will be labelled by a different column.")

        miro_col = self.cols["miro_id"]["id"]
        self.rows: dict[str, dict] = {}
        for row in sheet.get("rows", []):
            cells = {c["columnId"]: c.get("value") for c in row.get("cells", [])}
            key = cells.get(miro_col)
            if isinstance(key, str) and key.startswith(("miro:", "miro-frame:")):
                self.rows[key] = {"id": row["id"], "cells": cells}
        print(f"Sheet '{sheet.get('name')}': {len(self.rows)} rows already linked to Miro.")

    def cells_for(self, values: dict, current: dict | None) -> list[dict]:
        cells = []
        for key, value in values.items():
            column = self.cols.get(key)
            if column is None:
                continue
            if isinstance(value, date):
                value = value.isoformat()
            if current is not None and same(column, current["cells"].get(column["id"]), value):
                continue
            if value is None or value == "":
                if current is None:
                    continue
                cells.append({"columnId": column["id"], "value": ""})
                continue
            cell = {"columnId": column["id"], "value": value}
            if key == "assignee":
                cell["strict"] = False
            cells.append(cell)
        return cells

    def add(self, rows: list[dict], label: str) -> list[dict]:
        if not rows:
            return []
        self.counts["added"] += len(rows)
        print(f"Add {len(rows)} {label}")
        if self.dry_run:
            return [{"id": f"(new {i})"} for i in range(len(rows))]
        created = []
        for batch in chunks(rows, 200):
            created.extend(self.api.call("POST", f"/sheets/{self.sheet_id}/rows", json=batch).get("result", []))
        return created

    def update(self, rows: list[dict]):
        if not rows:
            return
        self.counts["updated"] += len(rows)
        print(f"Update {len(rows)} rows")
        if self.dry_run:
            return
        for batch in chunks(rows, 200):
            self.api.call("PUT", f"/sheets/{self.sheet_id}/rows", json=batch)

    def delete(self, row_ids: list[int]):
        if not row_ids:
            return
        self.counts["deleted"] += len(row_ids)
        print(f"Delete {len(row_ids)} rows no longer on the board")
        if self.dry_run:
            return
        for batch in chunks(row_ids, 100):
            ids = ",".join(str(i) for i in batch)
            self.api.call("DELETE", f"/sheets/{self.sheet_id}/rows",
                          params={"ids": ids, "ignoreRowsNotFound": "true"})

    def run(self, tasks: list[dict], delete_removed: bool):
        updates = []

        # Phase rows first, so tasks can be indented beneath them.
        # Their dates are left to Smartsheet, which rolls them up from the tasks.
        phase_row_ids: dict[str, object] = {}
        new_phases = []
        for task in tasks:
            key = task["phase_key"]
            if not key or key in phase_row_ids or key in (p["key"] for p in new_phases):
                continue
            values = {"name": task["phase"], "miro_id": key, "phase": task["phase"]}
            existing = self.rows.get(key)
            if existing:
                phase_row_ids[key] = existing["id"]
                cells = self.cells_for(values, existing)
                if cells:
                    updates.append({"id": existing["id"], "cells": cells})
                else:
                    self.counts["unchanged"] += 1
            else:
                new_phases.append({"key": key, "cells": self.cells_for(values, None)})
        created = self.add([{"toBottom": True, "cells": p["cells"]} for p in new_phases], "phase rows (Miro frames)")
        for phase, row in zip(new_phases, created):
            phase_row_ids[phase["key"]] = row["id"]

        # Task rows, grouped by parent because Smartsheet adds one location per call.
        new_by_parent: dict[object, list[dict]] = {}
        for task in tasks:
            values = {
                "name": task["name"], "start": task["start"], "end": task["end"],
                "assignee": task["assignee"], "phase": task["phase"], "miro_id": task["key"],
            }
            existing = self.rows.get(task["key"])
            if existing:
                cells = self.cells_for(values, existing)
                if cells:
                    updates.append({"id": existing["id"], "cells": cells})
                else:
                    self.counts["unchanged"] += 1
            else:
                parent = phase_row_ids.get(task["phase_key"]) if task["phase_key"] else None
                new_by_parent.setdefault(parent, []).append(self.cells_for(values, None))
                print(f"  + {task['name']}  {task['start'] or '-'} → {task['end'] or '-'}"
                      + (f"  [{task['phase']}]" if task["phase"] else ""))

        for parent, cell_lists in new_by_parent.items():
            location = {"toBottom": True}
            if parent is not None and not str(parent).startswith("(new"):
                location["parentId"] = parent
            label = "task rows" + (" under a phase" if parent is not None else "")
            self.add([dict(location, cells=cells) for cells in cell_lists], label)

        self.update(updates)

        if delete_removed:
            wanted = {t["key"] for t in tasks} | set(phase_row_ids)
            self.delete([row["id"] for key, row in self.rows.items() if key not in wanted])

        c = self.counts
        prefix = "Dry run, nothing written: would have" if self.dry_run else "Done:"
        print(f"{prefix} added {c['added']}, updated {c['updated']}, deleted {c['deleted']}, "
              f"{c['unchanged']} unchanged.")


# ---------------------------------------------------------------- main

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="show the changes without writing to Smartsheet")
    parser.add_argument("--miro-json", help="read board items from a saved JSON file instead of the Miro API")
    args = parser.parse_args()
    dry_run = args.dry_run or flag("DRY_RUN", False)

    item_types = [t.strip() for t in (setting("MIRO_ITEM_TYPES", "card,sticky_note") or "").split(",") if t.strip()]
    date_order = (setting("DATE_ORDER", "DMY") or "DMY").upper()

    try:
        if args.miro_json:
            with open(args.miro_json, encoding="utf-8") as fh:
                saved = json.load(fh)
            items, members = saved.get("items", []), saved.get("members", {})
        else:
            miro = Api(MIRO_API, setting("MIRO_TOKEN", required=True))
            items, members = read_miro(miro, setting("MIRO_BOARD_ID", required=True), item_types)
        items = [i for i in items if i.get("type") in item_types or i.get("type") == "frame"]

        tasks = build_tasks(items, members, date_order, flag("INCLUDE_UNDATED_CARDS", True))
        print(f"Miro board: {len(items)} items read, {len(tasks)} tasks found.")
        if not tasks:
            print("No tasks to sync. Check that cards have dates, or that dates are written in the sticky notes.")
            return 0

        token = setting("SMARTSHEET_TOKEN")
        if dry_run and not token:
            for t in tasks:
                print(f"  {t['start'] or '-'} → {t['end'] or '-'}  {t['name']}"
                      + (f"  [{t['phase']}]" if t["phase"] else "")
                      + (f"  ({t['assignee']})" if t["assignee"] else ""))
            print("Dry run without SMARTSHEET_TOKEN: listed the tasks only, did not compare with the sheet.")
            return 0

        sheet = SheetSync(Api(SMARTSHEET_API, setting("SMARTSHEET_TOKEN", required=True)),
                          setting("SMARTSHEET_SHEET_ID", required=True), dry_run)
        sheet.load()
        sheet.run(tasks, flag("DELETE_REMOVED", False))
    except ApiError as err:
        print(f"Error: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
