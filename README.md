# Miro → Smartsheet Gantt sync

A GitHub Action that reads tasks from a Miro board and keeps them in a Smartsheet
sheet that you view as a Gantt chart. By default it runs every hour on weekdays.
You can also start it by hand from the **Actions** tab.

## How it reads the board

| On the Miro board | In Smartsheet |
|---|---|
| Card | One task row. The start and due dates come from the card's date fields. |
| Card with no dates | Still a task row, with empty dates. Set `INCLUDE_UNDATED_CARDS=false` to skip these. |
| Sticky note that contains dates | One task row. The first date in the text is the start and the last is the end. Example: `Design review 03/12/2026 - 10/12/2026` |
| Sticky note without dates | Skipped |
| Frame | A parent "phase" row. The tasks inside the frame are indented under it. |

Dates written in text can be `2026-12-03` or `03/12/2026`. By default `03/12/2026`
means 3 December (day first). Set `DATE_ORDER=MDY` for month first.

The sync matches rows using the **Miro ID** column, so running it again updates
existing rows instead of adding duplicates. It only changes the cells it manages.
Columns you add yourself, such as % Complete, Predecessors or comments, are never touched.

## One-time setup

### 1. Set up the Smartsheet sheet

1. In Smartsheet, create a new **Project** sheet (or a blank grid).
2. Make sure it has these columns. The names must match exactly.
   - **Task Name** (the primary column)
   - **Start Date** and **End Date** (date columns)
   - **Miro ID** (text). You can hide this column; the sync needs it to match rows.
   - Optional: **Assigned To** and **Phase**
3. Switch to **Gantt View**. In the project settings, pick Start Date and End Date as the Gantt dates.
4. Copy the sheet ID from **File → Properties**.

To use different column names, set the `COL_TASK`, `COL_START`, `COL_END`,
`COL_ASSIGNEE`, `COL_PHASE` and `COL_MIRO_ID` variables.

### 2. Get API tokens

- **Miro:** go to *Profile settings → Your apps → Create new app*. Give it the
  `boards:read` permission, install it on the team that owns the board, and copy the access token.
- **Smartsheet:** go to *Account → Apps & Integrations → API Access → Generate new access token*.

### 3. Add them to the GitHub repo

Push this folder to a GitHub repository. Then open *Settings → Secrets and variables → Actions*.

**Secrets** (these stay hidden):

| Name | Value |
|---|---|
| `MIRO_TOKEN` | Miro access token |
| `SMARTSHEET_TOKEN` | Smartsheet API token |

**Variables:**

| Name | Value |
|---|---|
| `MIRO_BOARD_ID` | `uXjVEfAoGq4=` (the part of the board URL after `/board/`) |
| `SMARTSHEET_SHEET_ID` | the sheet ID from step 1 |
| `MIRO_ITEM_TYPES` | optional, default `card,sticky_note` |
| `DATE_ORDER` | optional, `DMY` (default) or `MDY` |
| `INCLUDE_UNDATED_CARDS` | optional, default `true` |
| `DELETE_REMOVED` | optional, default `false`. If `true`, rows whose Miro item was deleted are removed from the sheet. |

### 4. First run

Go to **Actions → Miro to Smartsheet Gantt → Run workflow** and tick **Dry run**.
The log lists every row the sync would add or change, and nothing is written.
When the list looks right, run it again without Dry run.

## Run it on your own computer

```powershell
pip install -r requirements.txt
$env:MIRO_TOKEN = "..."; $env:MIRO_BOARD_ID = "uXjVEfAoGq4="
$env:SMARTSHEET_TOKEN = "..."; $env:SMARTSHEET_SHEET_ID = "..."
python sync.py --dry-run
```

To try the date parsing without any tokens, run it on the sample board data:

```powershell
python sync.py --dry-run --miro-json sample/miro_items.json
```

## Limits

- If a task moves into a different frame on the board, its row keeps its old place
  in the sheet. Only the Phase column is updated. Drag the row in Smartsheet to fix the indent.
- If dependencies are turned on in the sheet, Smartsheet calculates the phase rows'
  dates from their tasks. That is why the sync never writes dates on phase rows.
- Scheduled runs on GitHub can start a few minutes late. GitHub also pauses schedules
  in repos with no activity for 60 days.
