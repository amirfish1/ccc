"""Move a session into another folder without losing its conversation.

Claude Code finds a transcript by the folder it is launched from, so moving a
session means moving its files *and* resuming it from the new folder. A running
process keeps appending to the old location by name, so for a live session the
old names stay behind as symlinks until that process exits. Without them the
process would start a second, split transcript.
"""

import fnmatch
import json
import os
import shutil
import threading
import time
from pathlib import Path

from ccc_server import core as _core

_LINKS_LOCK = threading.Lock()
_SWEEP_SECONDS = 300


def _links_file():
    return _core._SESSION_CWD_OVERRIDE_FILE.parent / "session-move-links.json"


def _load_links():
    try:
        data = json.loads(_links_file().read_text())
    except (OSError, ValueError):
        return []
    return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []


def _save_links(rows):
    path = _links_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(rows, indent=2))
    os.replace(tmp, path)


def _pid_alive(pid):
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except (OSError, TypeError, ValueError):
        return True
    return True


def _find_transcript(sid):
    """The real transcript file; links left by an earlier move don't count."""
    root = _core.PROJECTS_ROOT
    if not root.is_dir():
        return None
    found = [p for p in root.glob(f"*/{sid}.jsonl") if p.is_file() and not p.is_symlink()]
    return max(found, key=lambda p: p.stat().st_mtime) if found else None


def _drop_link(path):
    if path.is_symlink():
        path.unlink()


def _move_transcript(src, dest, keep_link):
    if not keep_link:
        os.rename(src, dest)
        return
    # Hardlink, then swap a symlink over the old name: a writer that opens the
    # old path at any instant reaches the same file.
    os.link(src, dest)
    tmp = src.with_name(f".{src.name}.moving")
    try:
        _drop_link(tmp)
        os.symlink(dest, tmp)
        os.replace(tmp, src)
    except OSError:
        os.unlink(dest)
        raise


def copy_notes(src_dir, dest_dir, pattern):
    """Copy matching project memory notes. Never overwrites a note."""
    src_mem, dest_mem = src_dir / "memory", dest_dir / "memory"
    if not src_mem.is_dir():
        return {"copied": [], "skipped": []}
    copied, skipped = [], []
    for note in sorted(src_mem.glob("*.md")):
        if note.name == "MEMORY.md" or not fnmatch.fnmatch(note.name, pattern):
            continue
        if (dest_mem / note.name).exists():
            skipped.append(note.name)
            continue
        dest_mem.mkdir(parents=True, exist_ok=True)
        shutil.copy2(note, dest_mem / note.name)
        copied.append(note.name)
    try:
        index = (src_mem / "MEMORY.md").read_text().splitlines()
    except OSError:
        index = []
    lines = [ln for ln in index if any(f"({name})" in ln for name in copied)]
    if lines:
        dest_index = dest_mem / "MEMORY.md"
        old = dest_index.read_text() if dest_index.exists() else ""
        if old and not old.endswith("\n"):
            old += "\n"
        dest_index.write_text(old + "\n".join(lines) + "\n")
    return {"copied": copied, "skipped": skipped}


def move_session(sid, target_path, notes=None):
    """Move `sid` to `target_path`. Returns the JSON-ready result."""
    target = Path(target_path).resolve()
    root = _core.PROJECTS_ROOT
    old_cwd = _core.find_session_cwd(sid)
    src = _find_transcript(sid)
    if src is None and not old_cwd:
        return {"ok": False, "error": f"session not found: {sid}"}
    result = {"ok": True, "session_id": sid, "from_folder": old_cwd or "",
              "folder": str(target), "moved": False, "live": False}
    if src is not None:
        dest_dir = root / _core._encode_project_slug(target)
        dest = dest_dir / src.name
        old_dir = src.parent
        if old_dir != dest_dir:
            try:
                status = _core.session_live_status(sid, old_cwd) or {}
            except Exception:
                status = {"live": True}  # unknown: the link is the safe choice
            live = bool(status.get("live"))
            side_src, side_dest = old_dir / sid, dest_dir / sid
            try:
                dest_dir.mkdir(parents=True, exist_ok=True)
                # Links here are leftovers of a move in the other direction.
                _drop_link(dest)
                _drop_link(side_dest)
                for path in (dest, side_dest):
                    if path.exists():
                        return {"ok": False, "error": f"destination already exists: {path}"}
                _move_transcript(src, dest, live)
                if side_src.is_dir() and not side_src.is_symlink():
                    os.rename(side_src, side_dest)
                    if live:
                        os.symlink(side_dest, side_src)
            except OSError as e:
                return {"ok": False, "error": f"move failed: {e}"}
            if live:
                with _LINKS_LOCK:
                    _save_links(_load_links() + [{
                        "session_id": sid, "pid": status.get("pid"),
                        "paths": [str(src), str(side_src)]}])
                start_link_sweeper()
            result.update(moved=True, live=live)
            result["from"], result["to"] = str(src), str(dest)
        result["path"] = str(dest)
        if notes and old_dir != dest_dir:
            result["notes"] = copy_notes(old_dir, dest_dir, notes)
    # Resume, the row's folder and its grouping all follow the files.
    _core._set_session_cwd_override(sid, str(target))
    pins = _core._load_repo_pins()
    pins[sid] = str(target)
    _core._save_repo_pins(pins)
    return result


def sweep_links():
    """Remove links whose process has exited. Returns how many moves remain."""
    with _LINKS_LOCK:
        rows = _load_links()
        keep = []
        for row in rows:
            pid = row.get("pid")
            if pid:
                busy = _pid_alive(pid)
            else:
                sid = str(row.get("session_id") or "")
                busy = bool((_core.session_live_status(sid, _core.find_session_cwd(sid)) or {}).get("live"))
            if busy:
                keep.append(row)
                continue
            for raw in row.get("paths") or []:
                try:
                    _drop_link(Path(raw))
                except OSError:
                    pass
        if len(keep) != len(rows):
            _save_links(keep)
        return len(keep)


_sweeper = None


def start_link_sweeper():
    """Run the sweep in the background while any link is waiting."""
    global _sweeper
    if not _load_links() or (_sweeper and _sweeper.is_alive()):
        return

    def loop():
        while True:
            try:
                if not sweep_links():
                    return
            except Exception:
                pass
            time.sleep(_SWEEP_SECONDS)

    _sweeper = threading.Thread(target=loop, name="session-move-links", daemon=True)
    _sweeper.start()
