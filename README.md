# Text → iCalendar (.ics) Event Extractor (with Event Picker UI)

This Python command-line tool reads free-form text, uses the OpenAI API (model: `gpt-5.2`) to detect **one or more** calendar events, then lets you **choose which events to include** in a generated iCalendar file (`.ics`).

It’s compatible with **Google Calendar**, **Apple Calendar**, **Outlook**, and most calendar apps.

---

## What it does

1. Reads **multi-line text** from standard input (stdin)
2. Sends the text to the OpenAI API (paid API key required)
3. Extracts **one or multiple events** as structured JSON
4. Resolves relative dates (e.g. “järgmise nädala reedel”) using your computer’s current date/time
5. Uses your computer’s **local timezone**
6. Applies defaults:
   - **Date with no time** → all-day event
   - **Missing end time** → defaults to **+30 minutes** (timed) or **+1 day** (all-day, exclusive end)
7. If multiple events are found:
   - Opens a **GUI picker window with checkboxes** (mac-friendly) so you can select exactly which events you want
8. Writes a single `.ics` file containing only the selected events

---

## Requirements

- Python **3.10+**
- OpenAI API key (paid)
- Tkinter for the GUI picker:
  - **macOS / Windows:** usually included with Python
  - **Linux:** often requires an extra package (see below)

---

## Install (venv + requirements.txt)

### 1) Create and activate a virtual environment

macOS / Linux:

```bash
python -m venv .venv
source .venv/bin/activate
```

Windows (PowerShell):

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
```

### 2) Install dependencies

```bash
pip install -r requirements.txt
```

---

## Configure API key

### Option A: environment variable (recommended)

macOS / Linux:

```bash
export OPENAI_API_KEY="your_api_key_here"
```

Windows (PowerShell):

```powershell
setx OPENAI_API_KEY "your_api_key_here"
```

Restart the terminal after using `setx`.

### Option B: fallback file `SetKey.sh`

If `OPENAI_API_KEY` is not set, the script will look for `SetKey.sh` (or a path you provide with `--setkey`) containing:

```sh
export OPENAI_API_KEY="your_api_key_here"
```

Security tip:

```bash
chmod 600 SetKey.sh
```

Do **not** commit this file to git.

---

## Usage

### Paste text manually

```bash
python event_from_text.py
```

Paste your text and finish input:

- macOS/Linux: **Ctrl + D**
- Windows: **Ctrl + Z**, then **Enter**

### Pipe a file

```bash
python event_from_text.py < input.txt
```

---

## Multiple events: how selection works

If multiple events are detected, a GUI window opens where you can:

- tick checkboxes for the events you want
- click a row to view details (title, start/end, location, description)
- press **OK** to create the `.ics` file

If the GUI cannot be opened (e.g., on a headless server), the tool falls back to terminal selection.

---

## Flags

### `--all`
Include all detected events (no GUI prompt):

```bash
python event_from_text.py --all < input.txt
```

### `--none`
Include no events and exit:

```bash
python event_from_text.py --none < input.txt
```

### `--out`
Change output filename:

```bash
python event_from_text.py --out my_events.ics < input.txt
```

### `--setkey`
Use a specific `SetKey.sh` path:

```bash
python event_from_text.py --setkey /path/to/SetKey.sh < input.txt
```

---

## Output

- Writes: `event.ics` (or the file you set via `--out`)
- Prints selected event details (including location and description) to the console

---

## Importing into Google Calendar

Google Calendar supports importing `.ics` files:
- Google Calendar → Settings → Import & Export → Import

(Apple Calendar/Outlook can open `.ics` directly as well.)

---

## Linux note (Tkinter)

If you don’t get the GUI picker on Linux, install Tkinter:

Debian/Ubuntu:

```bash
sudo apt-get install python3-tk
```

Fedora:

```bash
sudo dnf install python3-tkinter
```

---

## Troubleshooting

### “Missing OPENAI_API_KEY”
- Set `OPENAI_API_KEY` in your shell **or** create `SetKey.sh`
- If using Windows `setx`, restart the terminal

### “No valid events after normalization”
The model likely returned an empty or non-ISO `start`. The program prints the model JSON output to stderr in that case.
Try giving a more specific date/time, or include context if the text is relative.

---

## License

MIT (or your preferred license)
