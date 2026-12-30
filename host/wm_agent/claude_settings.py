"""Merge work-monitor into a Claude Code settings.json and back out (SPEC FR-H3, FR-H4).

install:   append one hook entry per event (never touching foreign entries);
           move the current statusLine command verbatim into the chain file and
           put the tee wrapper in its place. Backup first. Idempotent.
uninstall: drop entries running wm_hook.py / wm_statusline.py; restore the
           original statusLine from the chain file.
"""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

EVENTS = ["SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse",
          "PermissionRequest", "Notification", "Stop", "StopFailure", "SessionEnd"]
OUR_SCRIPTS = ("wm_hook.py", "wm_statusline.py")
CHAIN_HEADER = "# work-monitor: original statusLine command, restored by uninstall\n"

DEFAULT_CHAIN = Path("~/.config/work-monitor/statusline-chain.sh").expanduser()
DEFAULT_HOME = Path("~/.local/share/work-monitor").expanduser()


def _ours(cmd) -> bool:
    return any(s in (cmd or "") for s in OUR_SCRIPTS)


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _save(path: Path, data: dict) -> Path | None:
    backup = None
    if path.exists():
        stem = f"{path.name}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
        backup, n = path.with_name(stem), 1
        while backup.exists():  # install+uninstall within one second must not overwrite the original
            backup, n = path.with_name(f"{stem}-{n}"), n + 1
        shutil.copy2(path, backup)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)
    return backup


def install(settings: Path, python: str, hooks_dir: str, chain_file: Path = DEFAULT_CHAIN,
            dry_run: bool = False) -> list[str]:
    data = _load(settings)
    changes: list[str] = []
    hook_cmd = f'"{python}" "{hooks_dir}/wm_hook.py"'
    sl_cmd = f'"{python}" "{hooks_dir}/wm_statusline.py"'

    hooks = data.setdefault("hooks", {})
    for ev in EVENTS:
        groups = hooks.setdefault(ev, [])
        if any(_ours(h.get("command")) for g in groups for h in g.get("hooks", [])):
            continue
        groups.append({"hooks": [{"type": "command", "command": hook_cmd, "timeout": 5}]})
        changes.append(f"hook {ev}")

    sl = data.get("statusLine") or {}
    if not _ours(sl.get("command")):
        orig = sl.get("command")
        if orig:
            changes.append(f"statusLine chained -> {chain_file}")
            if not dry_run:
                chain_file.parent.mkdir(parents=True, exist_ok=True)
                chain_file.write_text(CHAIN_HEADER + orig + "\n", encoding="utf-8")
        data["statusLine"] = {**sl, "type": "command", "command": sl_cmd}
        changes.append("statusLine -> wm_statusline.py")

    if changes and not dry_run:
        backup = _save(settings, data)
        if backup:
            changes.append(f"backup {backup}")
    return changes


def uninstall(settings: Path, chain_file: Path = DEFAULT_CHAIN, dry_run: bool = False) -> list[str]:
    if not settings.exists():
        return []
    data = _load(settings)
    changes: list[str] = []

    hooks = data.get("hooks") or {}
    for ev in list(hooks):
        kept_groups = []
        for g in hooks[ev]:
            kept = [h for h in g.get("hooks", []) if not _ours(h.get("command"))]
            if len(kept) != len(g.get("hooks", [])):
                changes.append(f"hook {ev} removed")
            if kept:
                kept_groups.append({**g, "hooks": kept})
        if kept_groups:
            hooks[ev] = kept_groups
        else:
            del hooks[ev]

    sl = data.get("statusLine") or {}
    if _ours(sl.get("command")):
        if chain_file.exists():
            text = chain_file.read_text(encoding="utf-8")
            orig = text[len(CHAIN_HEADER):] if text.startswith(CHAIN_HEADER) else text
            data["statusLine"] = {**sl, "command": orig[:-1] if orig.endswith("\n") else orig}
            changes.append("statusLine restored from chain file")
        else:
            del data["statusLine"]
            changes.append("statusLine removed")

    if changes and not dry_run:
        backup = _save(settings, data)
        if backup:
            changes.append(f"backup {backup}")
    return changes
