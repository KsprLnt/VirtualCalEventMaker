#!/usr/bin/env python3
"""
event_from_text.py

Reads multi-line text from stdin, uses OpenAI (model: gpt-5.2) to detect 1+ calendar
events, then (if multiple events) opens a GUI window to let the user choose which
events to include, and finally writes a single iCalendar file containing only the
selected VEVENTs.

Key features:
- Supports non-English input (e.g., Estonian)
- Resolves relative dates (e.g., "järgmise nädala reedel") using the computer's current local time
- Uses the computer's local timezone
- Defaults (per event):
  - Date with no time -> all-day event
  - Missing end -> +30 minutes (timed) or +1 day (all-day, exclusive end)
- Selection:
  - If multiple events are detected:
      - default: GUI picker (checkboxes; mac-friendly)
      - --all: include all events (no GUI)
      - --none: include none (no GUI)
  - If GUI is not available (headless), falls back to terminal selection.

API key loading:
- Uses OPENAI_API_KEY from environment
- If missing, loads it from SetKey.sh containing a line like:
    export OPENAI_API_KEY="sk-..."
"""

import os
import sys
import json
import re
import argparse
from dataclasses import dataclass
from typing import Any, Dict, List, Optional
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from openai import OpenAI
from dateutil import parser as dtparser
from dateutil.tz import tzlocal
from icalendar import Calendar, Event


# -----------------------------
# Config
# -----------------------------

MODEL_NAME = "gpt-5.2"
DEFAULT_DURATION_MINUTES = 30
DEFAULT_OUT_FILE = "event.ics"
DEFAULT_SETKEY_FILE = os.getenv("OPENAI_SETKEY_FILE", "SetKey.sh")

LOCAL_TZINFO = tzlocal()
LOCAL_TIMEZONE_NAME = LOCAL_TZINFO.tzname(datetime.now()) or "UTC"


# -----------------------------
# Data model
# -----------------------------

@dataclass
class ExtractedEvent:
    title: str
    start: str
    end: str
    timezone: str
    all_day: bool
    location: str
    description: str


# -----------------------------
# CLI
# -----------------------------

def parse_args(argv: List[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Extract calendar events from text and generate an iCalendar (.ics) file."
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--all", action="store_true", help="Include all detected events (no GUI).")
    group.add_argument("--none", action="store_true", help="Include no events and exit (no GUI).")
    parser.add_argument("--out", default=DEFAULT_OUT_FILE, help=f"Output .ics filename (default: {DEFAULT_OUT_FILE})")
    parser.add_argument("--setkey", default=DEFAULT_SETKEY_FILE, help=f"Path to SetKey.sh fallback file (default: {DEFAULT_SETKEY_FILE})")
    return parser.parse_args(argv)


# -----------------------------
# Input
# -----------------------------

def read_multiline_stdin() -> str:
    return sys.stdin.read().strip()


# -----------------------------
# API key loading (env -> SetKey.sh)
# -----------------------------

def load_api_key_from_setkey(path: str) -> Optional[str]:
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            content = f.read()
    except OSError:
        return None

    m = re.search(r"(?m)^\s*export\s+OPENAI_API_KEY\s*=\s*(.+?)\s*$", content)
    if not m:
        return None

    raw = m.group(1).strip()
    if (raw.startswith('"') and raw.endswith('"')) or (raw.startswith("'") and raw.endswith("'")):
        raw = raw[1:-1]
    raw = raw.strip()
    return raw or None


def get_openai_api_key(setkey_path: str) -> Optional[str]:
    key = os.environ.get("OPENAI_API_KEY")
    if key and key.strip():
        return key.strip()

    key = load_api_key_from_setkey(setkey_path)
    if key:
        os.environ["OPENAI_API_KEY"] = key
        return key

    return None


# -----------------------------
# OpenAI: extract structured JSON (multiple events)
# -----------------------------

def extract_events_json(client: OpenAI, text: str) -> Dict[str, Any]:
    """
    Strict JSON response:
      {
        "is_event": bool,
        "reason": str,
        "events": [
          {"title","start","end","timezone","all_day","location","description"},
          ...
        ]
      }

    NOTE: Structured outputs uses a restricted JSON Schema subset:
    every key in 'properties' must be included in 'required'.
    """
    now_local = datetime.now(LOCAL_TZINFO)
    now_local_str = now_local.strftime("%Y-%m-%d %H:%M:%S")
    utc_offset = now_local.strftime("%z")  # e.g. +0200

    event_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "title": {"type": "string"},
            "start": {"type": "string"},       # ISO: YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS
            "end": {"type": "string"},         # ISO or empty string
            "timezone": {"type": "string"},
            "all_day": {"type": "boolean"},
            "location": {"type": "string"},
            "description": {"type": "string"},
        },
        "required": ["title", "start", "end", "timezone", "all_day", "location", "description"],
    }

    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "is_event": {"type": "boolean"},
            "reason": {"type": "string"},
            "events": {"type": "array", "items": event_schema},
        },
        "required": ["is_event", "reason", "events"],
    }

    prompt = f"""
You extract calendar events from text. The input may be in Estonian (or any language).

Current local date/time is: {now_local_str} (UTC offset {utc_offset}).
Use this as the reference to resolve relative phrases like:
- "next week Friday", "tomorrow", "järgmise nädala reedel", etc.

Return JSON that matches the schema exactly.

Rules:
- If the text does NOT describe any real calendar event(s), return:
  is_event=false, events=[], and explain briefly in reason.
- If it DOES describe one or more event(s), return:
  is_event=true, events=[...].
- Extract MULTIPLE events if present.
- If timezone is not specified in the text, use "{LOCAL_TIMEZONE_NAME}".
- If location is unknown, return empty string.
- If description is not explicitly given, create a short 1–3 sentence summary.

Date/time output format:
- ALWAYS output absolute ISO values (no relative words):
  - all-day: start="YYYY-MM-DD"
  - timed:   start="YYYY-MM-DDTHH:MM:SS"
  - end uses the same style as start (date for all-day, datetime for timed)
- If the text specifies a date but no start time: treat the event as all-day.
- If end is not explicitly specified:
  - If duration is mentioned (e.g. "kestab tund aega", "90 min", "2 hours"), compute end = start + duration.
  - Otherwise set end="" (empty string).

Text:
{text}
""".strip()

    resp = client.responses.create(
        model=MODEL_NAME,
        input=prompt,
        text={
            "format": {
                "type": "json_schema",
                "name": "event_extraction_multi",
                "schema": schema,
            }
        },
    )
    return json.loads(resp.output_text)


# -----------------------------
# Normalization / defaults
# -----------------------------

def normalize_event_times(ev: ExtractedEvent) -> ExtractedEvent:
    """
    Deterministic rules in code:
    - Use local computer timezone name
    - If start is date-only => all-day event
    - If end missing:
        * timed -> +30 minutes
        * all-day -> +1 day (exclusive end)
    - If timed end <= start -> set end = start + 30 minutes
    """
    ev.timezone = LOCAL_TIMEZONE_NAME

    start_str = (ev.start or "").strip()
    end_str = (ev.end or "").strip()

    if not start_str:
        return ev  # invalid; caller drops it

    # Date-only => all-day
    if "T" not in start_str:
        ev.all_day = True
        start_date = dtparser.isoparse(start_str).date()
        if not end_str:
            end_date = start_date + timedelta(days=1)
        else:
            end_date = dtparser.isoparse(end_str).date()
        ev.start = start_date.isoformat()
        ev.end = end_date.isoformat()
        return ev

    # Timed event
    ev.all_day = False
    start_dt = dtparser.isoparse(start_str)
    if start_dt.tzinfo is None:
        start_dt = start_dt.replace(tzinfo=LOCAL_TZINFO)
    else:
        start_dt = start_dt.astimezone(LOCAL_TZINFO)

    if not end_str or "T" not in end_str:
        end_dt = start_dt + timedelta(minutes=DEFAULT_DURATION_MINUTES)
    else:
        end_dt = dtparser.isoparse(end_str)
        if end_dt.tzinfo is None:
            end_dt = end_dt.replace(tzinfo=LOCAL_TZINFO)
        else:
            end_dt = end_dt.astimezone(LOCAL_TZINFO)

    if end_dt <= start_dt:
        end_dt = start_dt + timedelta(minutes=DEFAULT_DURATION_MINUTES)

    ev.start = start_dt.isoformat()
    ev.end = end_dt.isoformat()
    return ev


# -----------------------------
# Selection: GUI (checkboxes; mac-friendly) + fallback CLI
# -----------------------------

def choose_events_gui(events: List[ExtractedEvent]) -> List[ExtractedEvent]:
    """
    Checkbox-based GUI selector (mac-friendly).
    Click checkboxes to choose any combination (no Cmd/Shift needed).
    Returns selected events. Cancel/close -> [].
    Raises on GUI errors (caller will fallback).
    """
    import tkinter as tk
    from tkinter import ttk
    from tkinter import TclError

    try:
        root = tk.Tk()
    except TclError as e:
        raise RuntimeError("GUI not available (Tk/Tcl error).") from e

    root.title("Select events to create")
    root.geometry("1000x560")

    selected_vars = [tk.BooleanVar(value=False) for _ in events]
    selected_indices: List[int] = []

    def format_line(i: int, ev: ExtractedEvent) -> str:
        loc = ev.location or "-"
        return f"{i+1}. {ev.title}  [{ev.start} → {ev.end}]  @ {loc}"

    def show_details(idx: int):
        ev = events[idx]
        details.configure(state="normal")
        details.delete("1.0", "end")
        details.insert("end", f"Title: {ev.title}\n")
        details.insert("end", f"Start: {ev.start}\n")
        details.insert("end", f"End:   {ev.end}\n")
        details.insert("end", f"Timezone: {ev.timezone} (all_day={ev.all_day})\n")
        details.insert("end", f"Location: {ev.location or '(none)'}\n\n")
        details.insert("end", "Description:\n")
        details.insert("end", f"{ev.description or '(none)'}\n")
        details.configure(state="disabled")

    def select_all():
        for v in selected_vars:
            v.set(True)

    def select_none():
        for v in selected_vars:
            v.set(False)

    def on_ok():
        nonlocal selected_indices
        selected_indices = [i for i, v in enumerate(selected_vars) if v.get()]
        root.destroy()

    def on_cancel():
        nonlocal selected_indices
        selected_indices = []
        root.destroy()

    outer = ttk.Frame(root, padding=10)
    outer.pack(fill="both", expand=True)

    ttk.Label(
        outer,
        text="Multiple events detected. Tick the events you want to include in the .ics file:",
    ).pack(anchor="w")

    body = ttk.Frame(outer)
    body.pack(fill="both", expand=True, pady=(8, 0))

    # Left: scrollable checkbox list
    left = ttk.Frame(body)
    left.pack(side="left", fill="both", expand=True)

    canvas = tk.Canvas(left, highlightthickness=0)
    scrollbar = ttk.Scrollbar(left, orient="vertical", command=canvas.yview)
    scroll_frame = ttk.Frame(canvas)

    scroll_frame.bind(
        "<Configure>",
        lambda _e: canvas.configure(scrollregion=canvas.bbox("all"))
    )
    window_id = canvas.create_window((0, 0), window=scroll_frame, anchor="nw")

    def on_canvas_configure(event):
        canvas.itemconfigure(window_id, width=event.width)

    canvas.bind("<Configure>", on_canvas_configure)
    canvas.configure(yscrollcommand=scrollbar.set)

    canvas.pack(side="left", fill="both", expand=True)
    scrollbar.pack(side="right", fill="y")

    for i, ev in enumerate(events):
        row = ttk.Frame(scroll_frame, padding=(6, 4))
        row.pack(fill="x", expand=True)

        cb = ttk.Checkbutton(
            row,
            variable=selected_vars[i],
            command=lambda idx=i: show_details(idx),
        )
        cb.pack(side="left")

        label = ttk.Label(row, text=format_line(i, ev))
        label.pack(side="left", fill="x", expand=True, padx=(6, 0))

        def on_label_click(_evt, idx=i):
            selected_vars[idx].set(not selected_vars[idx].get())
            show_details(idx)

        label.bind("<Button-1>", on_label_click)

    # Right: details
    right = ttk.Frame(body, width=380)
    right.pack(side="right", fill="both", expand=False, padx=(10, 0))

    ttk.Label(right, text="Details").pack(anchor="w")
    details = tk.Text(right, height=20, wrap="word")
    details.pack(fill="both", expand=True)
    details.configure(state="disabled")

    if events:
        show_details(0)

    # Buttons
    buttons = ttk.Frame(outer)
    buttons.pack(fill="x", pady=(10, 0))

    ttk.Button(buttons, text="Select all", command=select_all).pack(side="left")
    ttk.Button(buttons, text="Select none", command=select_none).pack(side="left", padx=(8, 0))

    ttk.Button(buttons, text="Cancel", command=on_cancel).pack(side="right")
    ttk.Button(buttons, text="OK", command=on_ok).pack(side="right", padx=(0, 8))

    root.protocol("WM_DELETE_WINDOW", on_cancel)
    root.mainloop()

    return [events[i] for i in selected_indices]


def tty_input(prompt: str) -> str:
    """
    Terminal input that still works when stdin is piped.
    """
    try:
        if os.name == "nt":
            with open("CONIN$", "r", encoding="utf-8", errors="ignore") as tin, \
                 open("CONOUT$", "w", encoding="utf-8", errors="ignore") as tout:
                tout.write(prompt)
                tout.flush()
                return tin.readline().strip()
        else:
            with open("/dev/tty", "r", encoding="utf-8", errors="ignore") as tin, \
                 open("/dev/tty", "w", encoding="utf-8", errors="ignore") as tout:
                tout.write(prompt)
                tout.flush()
                return tin.readline().strip()
    except OSError:
        return input(prompt)


def parse_selection(s: str, n: int) -> List[int]:
    s = (s or "").strip().lower()
    if s in ("a", "all"):
        return list(range(n))
    if s in ("", "n", "none", "0"):
        return []

    chosen: set[int] = set()
    parts = [p.strip() for p in s.split(",") if p.strip()]
    for p in parts:
        if "-" in p:
            a, b = p.split("-", 1)
            a_i = int(a.strip())
            b_i = int(b.strip())
            if a_i > b_i:
                a_i, b_i = b_i, a_i
            for k in range(a_i, b_i + 1):
                if 1 <= k <= n:
                    chosen.add(k - 1)
        else:
            k = int(p)
            if 1 <= k <= n:
                chosen.add(k - 1)
    return sorted(chosen)


def choose_events_cli(events: List[ExtractedEvent]) -> List[ExtractedEvent]:
    n = len(events)
    print(f"\nMultiple events detected ({n}). Choose which ones to include:\n")
    for i, ev in enumerate(events, 1):
        print(f"{i}) {ev.title}")
        print(f"   Start: {ev.start}")
        print(f"   End:   {ev.end}")
        print(f"   Loc:   {ev.location or '(none)'}")
        print()

    while True:
        raw = tty_input("Select events (e.g. 1,3-4) or 'all' or 'none': ")
        try:
            idxs = parse_selection(raw, n)
        except ValueError:
            print("Invalid input. Examples: 1, 1,3, 2-4, all, none\n")
            continue
        selected = [events[i] for i in idxs]
        if not selected:
            confirm = tty_input("No events selected. Type 'yes' to confirm: ").strip().lower()
            if confirm == "yes":
                return []
            continue
        return selected


# -----------------------------
# iCalendar generation
# -----------------------------

def build_ics(events: List[ExtractedEvent]) -> bytes:
    cal = Calendar()
    cal.add("prodid", "-//Event Extractor//EN")
    cal.add("version", "2.0")

    now_utc = datetime.now(timezone.utc)

    for ev in events:
        ve = Event()
        ve.add("uid", f"{uuid4()}@event-from-text")
        ve.add("dtstamp", now_utc)
        ve.add("summary", ev.title)

        if ev.location:
            ve.add("location", ev.location)
        if ev.description:
            ve.add("description", ev.description)

        if ev.all_day:
            ve.add("dtstart", dtparser.isoparse(ev.start).date())
            ve.add("dtend", dtparser.isoparse(ev.end).date())
        else:
            ve.add("dtstart", dtparser.isoparse(ev.start))
            ve.add("dtend", dtparser.isoparse(ev.end))

        cal.add_component(ve)

    return cal.to_ical()


# -----------------------------
# Output printing
# -----------------------------

def print_events(events: List[ExtractedEvent]) -> None:
    for i, ev in enumerate(events, 1):
        print(f"\nEvent #{i}")
        print(f"  Title:       {ev.title}")
        print(f"  Start:       {ev.start}")
        print(f"  End:         {ev.end}")
        print(f"  Timezone:    {ev.timezone} (all_day={ev.all_day})")
        print(f"  Location:    {ev.location or '(none)'}")
        desc = (ev.description or "").strip()
        if desc:
            print("  Description: " + desc.replace("\n", "\n               "))
        else:
            print("  Description: (none)")


# -----------------------------
# Main
# -----------------------------

def main(argv: List[str]) -> int:
    args = parse_args(argv)

    text = read_multiline_stdin()
    if not text:
        print("No input text received.", file=sys.stderr)
        return 2

    api_key = get_openai_api_key(args.setkey)
    if not api_key:
        print("Missing OPENAI_API_KEY.", file=sys.stderr)
        print(f"Tried environment variable and fallback file: {args.setkey}", file=sys.stderr)
        return 2

    if args.none:
        print("Selected --none. Exiting without writing .ics.")
        return 0

    client = OpenAI(api_key=api_key)
    result = extract_events_json(client, text)

    if not result.get("is_event"):
        print("Not an event.")
        print("Reason:", result.get("reason", ""))
        return 0

    raw_events = result.get("events", [])
    normalized: List[ExtractedEvent] = []

    for e in raw_events:
        ev = ExtractedEvent(
            title=(e.get("title") or "").strip(),
            start=(e.get("start") or "").strip(),
            end=(e.get("end") or "").strip(),
            timezone=(e.get("timezone") or "").strip(),
            all_day=bool(e.get("all_day", False)),
            location=(e.get("location") or "").strip(),
            description=(e.get("description") or "").strip(),
        )
        ev = normalize_event_times(ev)
        if not ev.title or not ev.start:
            continue
        normalized.append(ev)

    if not normalized:
        print("No valid events after normalization.", file=sys.stderr)
        print("Model output was:", file=sys.stderr)
        print(json.dumps(result, ensure_ascii=False, indent=2), file=sys.stderr)
        return 3

    # Selection
    selected = normalized
    if len(normalized) > 1:
        if args.all:
            selected = normalized
        else:
            # Default: GUI picker
            try:
                selected = choose_events_gui(normalized)
            except Exception as gui_err:
                print(f"GUI selection unavailable ({gui_err}). Falling back to terminal selection.", file=sys.stderr)
                selected = choose_events_cli(normalized)

    if not selected:
        print("No events selected. Exiting without writing .ics.")
        return 0

    ics_bytes = build_ics(selected)
    with open(args.out, "wb") as f:
        f.write(ics_bytes)

    print(f"Wrote {args.out} with {len(selected)} event(s).")
    print_events(selected)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
