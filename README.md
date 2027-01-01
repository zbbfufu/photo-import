# photo-import

Sorts Google Takeout exports (Google Photos) into a photo library organised as `YYYY/YYYY-MM-DD_event`.

1. Put an extracted export in `<IMPORTS>/<name>/`.
2. "Prepare plan": leaves out what is already in the library (MD5) and proposes one folder per event.
3. Name, sort and approve the events, then "Import".

Moving photos to another folder puts them in the event of that folder, which is created when there is none.
Two events renamed alike become one.

Google Photos exports each retouched photo next to its original (`IMG_1-edited.jpg`). "Compare edited versions" shows
them side by side, sorted by kind of difference, to choose which ones to import, one by one or all at once.
Open a photo and hold it to see the original in the same place.

The interface follows the language of the browser: French, or English for any other language. The `FR`/`EN` button in the
header overrides it. Exports made from an English or a French Google account are recognised.

## Configuration

Everything is set with environment variables. The locations are mandatory absolute paths, without default value:

| Variable | Content |
| :--- | :--- |
| `PHOTOS` | Photo library |
| `IMPORTS` | Extracted exports, one folder per import |
| `STATE` | Plans, decisions, journals, registry, hashes: keep it |
| `THUMBNAILS` | Thumbnail cache: can be emptied |

The last three are created when missing, `PHOTOS` never is. The container user must be able to write to all four
(`securityContext.runAsUser` on Kubernetes).

Optional settings:

| Variable | Default | Use |
| :--- | :--- | :--- |
| `TZ` | `UTC` | Time zone in which the days are counted, e.g. `Europe/Paris` |
| `EVENT_MIN_FILES` | `20` | New files in a day from which the day becomes an event of its own, instead of going to `misc`; applies to the next plans |
| `LABEL_MISC` | `misc` | `2024/2024-01_misc`: days with few photos, one folder per month |
| `LABEL_TO_SORT` | `to_sort` | `2024/2024-01_misc/to_sort`: screenshots, messaging apps |
| `LABEL_UNNAMED` | `unnamed` | `2024/2024-05-01_unnamed`: must be renamed before approval |
| `LABEL_UNDATED` | `undated` | `2024/undated`: files without a date |
| `LABEL_NO_YEAR` | `no_year` | `no_year/undated`: files without even a year |

Don't change the labels while an import is in progress.

## Guarantees

- The library (`PHOTOS`) only receives final files: no temporary file, no renaming, no overwriting.
  The app refuses to start when one of its other folders is inside it.
- An interrupted copy is redone by the next import, thanks to `<STATE>/imports/<name>/journal.jsonl`.
- `registry.jsonl` remembers what was imported, excluded or skipped: a later export does not propose it again.

The app has **no authentication**: put it behind a proxy that provides it. Run a single instance.

## Development

    uv run pytest
    PHOTOS=$PWD/photos IMPORTS=$PWD/work/imports STATE=$PWD/work/state THUMBNAILS=$PWD/work/thumbnails \
      uv run uvicorn photo_import.app:app --reload

Interface texts and error messages are in `photo_import/static/en.json` and `fr.json`.
