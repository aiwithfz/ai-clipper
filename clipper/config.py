"""Loads config.yaml and exposes it as a nested dict. Re-reads the file when it changes,
so edits apply without restarting the app."""
from __future__ import annotations

import os
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
_CONFIG: dict | None = None
_MTIME = 0.0
CRLF, LF = chr(13) + chr(10), chr(10)


def load() -> dict:
    global _CONFIG, _MTIME
    f = ROOT / "config.yaml"
    try:
        mtime = f.stat().st_mtime
    except OSError:
        mtime = _MTIME
    if _CONFIG is None or mtime != _MTIME:
        try:
            with open(f, encoding="utf-8") as fh:
                _CONFIG = yaml.safe_load(fh) or {}
            _MTIME = mtime
        except (OSError, yaml.YAMLError):
            if _CONFIG is None:          # first load must work; later typos keep the last good config
                raise
    return _CONFIG


def get(path: str, default=None):
    """get("layout.face_ratio") -> value"""
    node = load()
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node


def set_value(path: str, value) -> None:
    """Change one "section.key" in config.yaml in place, keeping comments, layout and line endings."""
    section, key = path.split(".", 1)
    f = ROOT / "config.yaml"
    raw = f.read_bytes().decode("utf-8")
    nl = CRLF if CRLF in raw else LF
    lines = raw.splitlines()
    text = yaml.safe_dump(value, default_flow_style=True, allow_unicode=True).strip()
    if text.endswith("..."):
        text = text[:-3].strip()
    try:
        si = next(i for i, l in enumerate(lines) if re.match(rf"{re.escape(section)}:\s*(#.*)?$", l))
    except StopIteration:
        lines += ["", f"{section}:", f"  {key}: {text}"]
    else:
        end = si + 1
        while end < len(lines) and (lines[end][:1] in (" ", "\t") or not lines[end].strip()):
            end += 1
        for i in range(si + 1, end):
            m = re.match(rf"(\s+){re.escape(key)}:", lines[i])
            if m:
                new = f"{m.group(1)}{key}: {text}"
                c = re.search(r"\s#", lines[i][m.end():])        # keep a trailing comment, same column
                if c:
                    col = m.end() + c.start() + 1
                    new = (new.ljust(col) if len(new) < col else new + "  ") + lines[i][col:]
                lines[i] = new
                break
        else:
            lines.insert(si + 1, f"  {key}: {text}")
    with open(f, "w", encoding="utf-8", newline="") as fh:
        fh.write(nl.join(lines) + nl)


def data_dir() -> Path:
    d = Path(get("data_dir", "data"))
    if not d.is_absolute():
        d = ROOT / d
    d.mkdir(parents=True, exist_ok=True)
    return d


def resolve(p: str) -> Path:
    path = Path(os.path.expandvars(p))
    return path if path.is_absolute() else ROOT / path
