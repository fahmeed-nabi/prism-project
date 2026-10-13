"""Workspace-state digests for precise result-cache invalidation (M5).

A cached tool result is keyed on the digest of the state it depends on: a single file for reads,
the whole tracked tree for searches and shell commands. Any write that touches those files
changes the digest, so stale entries are never served.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

SKIP_DIRS = {".git", ".prism", "node_modules", "__pycache__", ".venv", "venv", ".pytest_cache",
             ".mypy_cache", ".ruff_cache", ".claude", ".pi"}


def file_digest(path: str | Path) -> str:
    p = Path(path)
    try:
        st = p.stat()
    except OSError:
        return "missing"
    h = hashlib.sha1()
    h.update(f"{st.st_size}".encode())
    with open(p, "rb") as f:
        for block in iter(lambda: f.read(1 << 16), b""):
            h.update(block)
    return h.hexdigest()[:16]


def tree_digest(root: str | Path) -> str:
    """Digest of every file's (relative path, size, mtime_ns) under root, skipping tool dirs.

    mtime+size is cheap and changes on every write the agent makes; it can only produce false
    invalidations (a touch without a content change), never a stale hit.
    """
    root = Path(root)
    h = hashlib.sha1()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for name in sorted(filenames):
            if ".sqlite" in name or name.endswith((".db", ".db-wal", ".db-shm")):
                continue  # Prism's own state store changes on every event
            full = Path(dirpath, name)
            try:
                st = full.stat()
            except OSError:
                continue
            rel = full.relative_to(root).as_posix()
            h.update(f"{rel}\0{st.st_size}\0{st.st_mtime_ns}\n".encode())
    return h.hexdigest()[:16]
