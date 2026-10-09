"""Dialogue assets — `dialogues/<stem>.json` files: sequences of speaker lines
that may branch through player-selected options. See spec/dialogue-v0.md.

Ported from Semi-FantasyConsole's tortoisengine/dialogue.py — same JSON shape
and the same action vocabulary, so a dialogue authored for either console reads
the same way. Two differences:

- A translated line uses FantasyConsole's `[t[key]]` placeholder (the one
  turtle_scene.cpp's resolve_t_placeholders() expands for text labels), not
  TortoiseMecha's `[<[key]>]`. `parse_text_key()` also accepts the TortoiseMecha
  form and an uppercase `[T[key]]` so copied/hand-written files still load;
  saving always writes `[t[key]]`.
- An action is loaded when its `"action"` key is true, OR when that key is
  absent but `"type"` is present (a common hand-authoring slip). An explicit
  `"action": false` still means "no action".

Pure data — no display logic and no runtime interpreter yet.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DIALOGUES_DIR = "dialogues"

ACTION_TYPES: tuple[str, ...] = (
    "var_set",
    "do_action",
    "jumpdialog",
    "changedialog",
    "finishdialog",
    "var_compare_text",
    "var_compare_number",
)
COMPARE_OPS: tuple[str, ...] = ("<", "<=", "==", "!=", ">=", ">")

# A line's text is either a literal string or exactly one translation placeholder
# — never a mix. Canonical form is [t[key]]; [T[key]] and [<[key]>] are read too.
_KEY_PATTERN = re.compile(r"^(?:\[[tT]\[([^\[\]]+)\]\]|\[<\[([^\[\]]+)\]>\])$")


def parse_text_key(text: str) -> str:
    """Return the translation key if `text` is exactly one placeholder, else ""."""
    match = _KEY_PATTERN.match(text.strip())
    if not match:
        return ""
    return (match.group(1) or match.group(2)).strip()


def key_placeholder(key: str) -> str:
    return f"[t[{key}]]"


@dataclass
class Action:
    type: str = ""
    content: dict = field(default_factory=dict)


@dataclass
class DialogueOption:
    text: str = ""
    action: Action | None = None


@dataclass
class DialogueLine:
    speaker: str = ""
    text: str = ""
    icon: str = ""
    id: str = ""
    options: list[DialogueOption] = field(default_factory=list)
    action: Action | None = None


@dataclass
class Dialogue:
    lines: list[DialogueLine] = field(default_factory=list)


def load_action(raw: dict) -> Action | None:
    flag = raw.get("action")
    if flag is None:
        if not raw.get("type"):
            return None
    elif not flag:
        return None
    content = raw.get("action_content", {})
    return Action(str(raw.get("type", "")), content if isinstance(content, dict) else {})


def action_to_envelope(action: Action | None) -> dict:
    """Nested-envelope form used inside var_compare_* cases/default."""
    if action is None:
        return {"action": False}
    return {"action": True, "type": action.type, "action_content": action.content}


def envelope_to_action(data: object) -> Action | None:
    if not isinstance(data, dict):
        return None
    return load_action(data)


def _normalize_text(text: str) -> str:
    key = parse_text_key(text)
    return key_placeholder(key) if key else text


def _load_option(raw: dict) -> DialogueOption:
    return DialogueOption(_normalize_text(str(raw.get("text", ""))), load_action(raw))


def _load_line(raw: dict) -> DialogueLine:
    return DialogueLine(
        str(raw.get("speaker", "")),
        _normalize_text(str(raw.get("text", ""))),
        str(raw.get("icon", "")),
        str(raw.get("id", "")),
        [_load_option(opt) for opt in raw.get("options", []) if isinstance(opt, dict)],
        load_action(raw),
    )


def dialogue_from_json(data: dict) -> Dialogue:
    lines = data.get("lines", []) if isinstance(data, dict) else []
    return Dialogue([_load_line(raw) for raw in lines if isinstance(raw, dict)])


def load_dialogue(path: Path) -> Dialogue:
    return dialogue_from_json(json.loads(path.read_text(encoding="utf-8")))


def _save_action(data: dict, action: Action | None) -> None:
    if action is None:
        return
    data["action"] = True
    data["type"] = action.type
    data["action_content"] = action.content


def _save_option(option: DialogueOption) -> dict:
    data: dict[str, Any] = {"text": option.text}
    _save_action(data, option.action)
    return data


def _save_line(line: DialogueLine) -> dict:
    data: dict[str, Any] = {"speaker": line.speaker, "text": line.text}
    if line.icon:
        data["icon"] = line.icon
    if line.id:
        data["id"] = line.id
    if line.options:
        data["options"] = [_save_option(o) for o in line.options]
    _save_action(data, line.action)
    return data


def dialogue_to_json(dialogue: Dialogue) -> dict:
    return {"lines": [_save_line(line) for line in dialogue.lines]}


def save_dialogue(dialogue: Dialogue, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(dialogue_to_json(dialogue), indent=2, ensure_ascii=False) + "\n"
    path.write_text(text, encoding="utf-8")


def list_dialogue_relpaths(project_root: Path) -> list[str]:
    """Every `dialogues/*.json`, project-relative with forward slashes."""
    dialogues_dir = project_root / DIALOGUES_DIR
    if not dialogues_dir.is_dir():
        return []
    return sorted(p.relative_to(project_root).as_posix() for p in dialogues_dir.glob("*.json"))


# Variables map onto the firmware's shared state_* store (spec/lua/state-v0.md):
# keys up to 31 chars, int32 values only (true/false are stored as 1/0).
STATE_KEY_MAX_LEN = 31


def _is_state_value(value: object) -> bool:
    return isinstance(value, bool) or (isinstance(value, int) and -(2**31) <= value < 2**31)


def validate_dialogue(dialogue: Dialogue) -> list[str]:
    """Authoring warnings (not errors): duplicate line ids, jumpdialog targets
    that don't exist in this file (including inside var_compare_* branches), and
    variables the state_* store can't hold (key too long, non-int32 value)."""
    warnings: list[str] = []
    ids: dict[str, int] = {}
    for i, line in enumerate(dialogue.lines):
        if line.id:
            if line.id in ids:
                warnings.append(f"line {i + 1}: duplicate id '{line.id}' (first on line {ids[line.id] + 1})")
            else:
                ids[line.id] = i

    def check(action: Action | None, where: str) -> None:
        if action is None:
            return
        var = action.content.get("var")
        if isinstance(var, str) and len(var.strip()) > STATE_KEY_MAX_LEN:
            warnings.append(f"{where}: variable '{var}' is longer than {STATE_KEY_MAX_LEN} chars")
        if action.type == "var_set" and not _is_state_value(action.content.get("value")):
            warnings.append(f"{where}: var_set value {action.content.get('value')!r} is not an int32/bool")
        if action.type == "jumpdialog":
            target = str(action.content.get("id", "")).strip()
            if not target:
                warnings.append(f"{where}: jumpdialog without a target id")
            elif target not in ids:
                warnings.append(f"{where}: jumpdialog target '{target}' not found")
        elif action.type == "var_compare_text":
            for value, env in (action.content.get("values") or {}).items():
                check(envelope_to_action(env), f"{where} [case '{value}']")
        elif action.type == "var_compare_number":
            for case in action.content.get("cases") or []:
                if isinstance(case, dict):
                    check(envelope_to_action(case.get("action")), f"{where} [case {case.get('op')} {case.get('threshold')}]")
            check(envelope_to_action(action.content.get("default")), f"{where} [default]")

    for i, line in enumerate(dialogue.lines):
        check(line.action, f"line {i + 1}")
        for j, option in enumerate(line.options):
            check(option.action, f"line {i + 1} option {j + 1}")
    return warnings
