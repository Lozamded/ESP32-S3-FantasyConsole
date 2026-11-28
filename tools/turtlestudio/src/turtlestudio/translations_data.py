"""Editor-facing read/write helpers for a project's translations/*.csv.

Same CSV shape build.py's _load_project_translations() merges into the bundle
(header `key,<lang>,<lang>...`, one row per key), but this module can locate a
single key's row across every CSV and write cells back in place instead of
merging. Ported from Semi-FantasyConsole's tortoisestudio/localization_data.py.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from pathlib import Path

TRANSLATIONS_DIR = "translations"

# Row cap for an auto-managed per-dialogue CSV (see dialogue_translation_target)
# before a new key spills into the next "<stem>_partN.csv".
DIALOGUE_CSV_MAX_ROWS = 200


@dataclass
class KeyLocation:
    path: Path
    languages: list[str] = field(default_factory=list)
    values: dict[str, str] = field(default_factory=dict)  # lang -> value, this file only


def list_translation_csv_paths(project_root: Path) -> list[Path]:
    translations_dir = project_root / TRANSLATIONS_DIR
    if not translations_dir.is_dir():
        return []
    return sorted(translations_dir.glob("*.csv"))


def _read_rows(path: Path) -> list[list[str]]:
    try:
        with path.open("r", encoding="utf-8", newline="") as f:
            return list(csv.reader(f))
    except OSError:
        return []


def find_key(project_root: Path, key: str) -> KeyLocation | None:
    """Return the first CSV (alphabetical, same order build.py merges in) with a row for `key`."""
    for path in list_translation_csv_paths(project_root):
        rows = _read_rows(path)
        if not rows:
            continue
        languages = [code.strip() for code in rows[0][1:]]
        for row in rows[1:]:
            if row and row[0].strip() == key:
                values = {
                    lang: (row[i + 1].strip() if i + 1 < len(row) else "")
                    for i, lang in enumerate(languages)
                }
                return KeyLocation(path=path, languages=languages, values=values)
    return None


def all_languages(project_root: Path) -> list[str]:
    """Every language code seen across every CSV header, first-seen order."""
    seen: list[str] = []
    for path in list_translation_csv_paths(project_root):
        rows = _read_rows(path)
        if not rows:
            continue
        for code in rows[0][1:]:
            code = code.strip()
            if code and code not in seen:
                seen.append(code)
    return seen


def all_keys(project_root: Path) -> list[str]:
    """Every translation key across every CSV, sorted for a picker/autocomplete."""
    keys: set[str] = set()
    for path in list_translation_csv_paths(project_root):
        for row in _read_rows(path)[1:]:
            if row and row[0].strip():
                keys.add(row[0].strip())
    return sorted(keys)


def dialogue_translation_target(project_root: Path, dialogue_stem: str) -> Path:
    """Where a brand-new key authored from dialogue `dialogue_stem` is written.

    Keys stay grouped by the dialogue they came from — translations/<stem>.csv —
    spilling into <stem>_part2.csv, _part3.csv... once a file reaches
    DIALOGUE_CSV_MAX_ROWS keys. Only used when the key doesn't exist anywhere yet
    (see find_key); an existing key always stays in the file it already lives in.
    """
    part = 1
    while True:
        name = f"{dialogue_stem}.csv" if part == 1 else f"{dialogue_stem}_part{part}.csv"
        path = project_root / TRANSLATIONS_DIR / name
        if not path.is_file():
            return path
        if len(_read_rows(path)) - 1 < DIALOGUE_CSV_MAX_ROWS:
            return path
        part += 1


def apply_key_values(csv_path: Path, edits: dict[tuple[str, str], str]) -> None:
    """Write `edits` ({(key, lang): value}) into csv_path, creating the CSV,
    the key's row, and/or the lang's column as needed."""
    rows = _read_rows(csv_path) if csv_path.is_file() else []
    if not rows:
        rows = [["key"]]
    header = rows[0]

    for lang in sorted({lang for _key, lang in edits}):
        if lang not in header:
            header.append(lang)
            for row in rows[1:]:
                row.append("")

    by_key = {row[0].strip(): row for row in rows[1:] if row and row[0].strip()}
    for (key, lang), value in edits.items():
        lang_idx = header.index(lang)
        row = by_key.get(key)
        if row is None:
            row = [key] + [""] * (len(header) - 1)
            rows.append(row)
            by_key[key] = row
        while len(row) <= lang_idx:
            row.append("")
        row[lang_idx] = value

    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", encoding="utf-8", newline="") as f:
        csv.writer(f, lineterminator="\n").writerows(rows)


# turtle_scene.cpp resolves a [t[key]] into a char[64] buffer (63 bytes + nul);
# longer values are cut off on the console. UTF-8 bytes, so accents count double.
TRANSLATION_MAX_BYTES = 63


def project_font_charset(project_root: Path) -> set[str] | None:
    """Union of every project font's charset, or None when the project has no fonts
    (nothing to check against)."""
    from turtlestudio.fonts import list_font_json_stems, read_font_file

    chars: set[str] = set()
    found = False
    for stem in list_font_json_stems(project_root):
        try:
            data = read_font_file(project_root, stem)
        except (OSError, ValueError):
            continue
        found = True
        chars.update(str(data.get("charset", "")))
    return chars if found else None


def cell_issues(value: str, charset: set[str] | None) -> list[str]:
    """Console-side problems with one translated value: too long for the firmware
    buffer, or characters no project font has a glyph for."""
    issues: list[str] = []
    size = len(value.encode("utf-8"))
    if size > TRANSLATION_MAX_BYTES:
        issues.append(f"{size} bytes > {TRANSLATION_MAX_BYTES} (cut off on the console)")
    if charset is not None:
        missing = sorted({ch for ch in value if ch not in charset and ch not in "\n"})
        if missing:
            issues.append("no glyph for: " + " ".join(repr(ch) for ch in missing))
    return issues


def read_table(path: Path) -> tuple[list[str], list[list[str]]]:
    """(languages, rows) of one CSV; each row is [key, value per language], padded."""
    rows = _read_rows(path)
    if not rows:
        return [], []
    languages = [code.strip() for code in rows[0][1:] if code.strip()]
    table = []
    for row in rows[1:]:
        if not row or not row[0].strip():
            continue
        values = [(row[i + 1].strip() if i + 1 < len(row) else "") for i in range(len(languages))]
        table.append([row[0].strip(), *values])
    return languages, table


def write_table(path: Path, languages: list[str], rows: list[list[str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["key", *languages])
        writer.writerows(rows)
