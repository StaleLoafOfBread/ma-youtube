#!/usr/bin/env python3
"""Sync custom Music Assistant providers from /share/ma_custom_providers into MA.

Safe to run repeatedly (on HA boot or after MA updates). Only restarts the
Music Assistant container when a provider file actually changed.
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

SOURCE_ROOT = Path("/share/ma_custom_providers")
CONTAINER_NAME = "addon_d5369777_music_assistant"
CONTAINER_PROVIDERS_DIR = "/data/providers"
IGNORED_NAMES = {"__pycache__", ".DS_Store", "Thumbs.db"}


def _run(cmd: list[str], check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, text=True, capture_output=True, check=check)


def _tree_digest(root: Path) -> str:
    hasher = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if any(part in IGNORED_NAMES for part in path.parts) or not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        hasher.update(rel.encode("utf-8"))
        hasher.update(path.read_bytes())
    return hasher.hexdigest()


def _container_digest(provider_name: str) -> str | None:
    target = f"{CONTAINER_PROVIDERS_DIR}/{provider_name}"
    snippet = (
        "import hashlib, pathlib; "
        f"root = pathlib.Path({target!r}); "
        "assert root.is_dir(); "
        "h = hashlib.sha256(); "
        "ign = {'__pycache__', '.DS_Store', 'Thumbs.db'}; "
        "[ (h.update(p.relative_to(root).as_posix().encode()), h.update(p.read_bytes())) "
        "for p in sorted(root.rglob('*')) "
        "if p.is_file() and not any(part in ign for part in p.parts) ]; "
        "print(h.hexdigest())"
    )
    proc = _run(["docker", "exec", CONTAINER_NAME, "python3", "-c", snippet], check=False)
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


def _find_providers(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    return sorted(
        entry for entry in root.iterdir() if entry.is_dir() and (entry / "manifest.json").is_file()
    )


def main() -> int:
    providers = _find_providers(SOURCE_ROOT)
    if not providers:
        print(f"No custom providers found in {SOURCE_ROOT}")
        return 0

    _run(["docker", "exec", CONTAINER_NAME, "mkdir", "-p", CONTAINER_PROVIDERS_DIR])

    changed = False
    for provider in providers:
        local_hash = _tree_digest(provider)
        remote_hash = _container_digest(provider.name)
        if local_hash == remote_hash:
            print(f"[ok] {provider.name} is already up to date")
            continue

        target = f"{CONTAINER_PROVIDERS_DIR}/{provider.name}"
        print(f"[sync] Updating {provider.name} -> {CONTAINER_NAME}:{target}")
        _run(["docker", "exec", CONTAINER_NAME, "rm", "-rf", target])
        _run(["docker", "cp", str(provider), f"{CONTAINER_NAME}:{target}"])
        changed = True

    if changed:
        print(f"[restart] Restarting {CONTAINER_NAME}")
        _run(["docker", "restart", CONTAINER_NAME])
    else:
        print("[done] No changes detected; restart skipped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
