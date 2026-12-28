#!/usr/bin/env python3
"""Sync custom Music Assistant providers from Git repos and local folders.

Reads repository URLs from /share/ma_custom_providers/repos.txt (one per line),
clones/updates them into /share/ma_custom_providers/.repos/, discovers every
provider directory containing manifest.json, and syncs it into Music Assistant.

Safe to run repeatedly (on HA boot or after MA updates). Only restarts the
Music Assistant container when a provider file actually changed.
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

SOURCE_ROOT = Path("/share/ma_custom_providers")
REPOS_FILE = SOURCE_ROOT / "repos.txt"
REPOS_CACHE_DIR = SOURCE_ROOT / ".repos"
CONTAINER_NAME = "addon_d5369777_music_assistant"
CONTAINER_PROVIDERS_DIR = "/data/providers"
IGNORED_NAMES = {"__pycache__", ".git", ".DS_Store", "Thumbs.db"}


def _run(cmd: list[str], check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, text=True, capture_output=True, check=check)


def _read_repo_urls(repos_file: Path) -> list[str]:
    if not repos_file.is_file():
        return []
    urls: list[str] = []
    for raw_line in repos_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        urls.append(line)
    return urls


def _repo_dir_name(url: str) -> str:
    name = url.rstrip("/").rsplit("/", 1)[-1]
    return name[:-4] if name.endswith(".git") else name


def _sync_repo(url: str) -> Path | None:
    REPOS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    target = REPOS_CACHE_DIR / _repo_dir_name(url)
    if (target / ".git").is_dir():
        print(f"[git] Pulling {url}")
        proc = _run(["git", "-C", str(target), "pull", "--ff-only"], check=False)
        if proc.returncode != 0:
            print(f"[warn] git pull failed for {url}: {proc.stderr.strip()}")
    else:
        print(f"[git] Cloning {url}")
        proc = _run(["git", "clone", "--depth", "1", url, str(target)], check=False)
        if proc.returncode != 0:
            print(f"[warn] git clone failed for {url}: {proc.stderr.strip()}")
            return None
    return target


def _discover_providers_in(root: Path) -> list[Path]:
    """Return provider dirs containing manifest.json at root or one level deep."""
    if not root.is_dir():
        return []
    if (root / "manifest.json").is_file():
        return [root]
    return sorted(
        entry
        for entry in root.iterdir()
        if entry.is_dir()
        and not entry.name.startswith(".")
        and (entry / "manifest.json").is_file()
    )


def _collect_providers() -> list[Path]:
    discovered: dict[str, Path] = {}
    for provider in _discover_providers_in(SOURCE_ROOT):
        discovered[provider.name] = provider

    for url in _read_repo_urls(REPOS_FILE):
        repo_dir = _sync_repo(url)
        if repo_dir is None:
            continue
        for provider in _discover_providers_in(repo_dir):
            discovered[provider.name] = provider

    return [discovered[name] for name in sorted(discovered)]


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
        "ign = {'__pycache__', '.git', '.DS_Store', 'Thumbs.db'}; "
        "[ (h.update(p.relative_to(root).as_posix().encode()), h.update(p.read_bytes())) "
        "for p in sorted(root.rglob('*')) "
        "if p.is_file() and not any(part in ign for part in p.parts) ]; "
        "print(h.hexdigest())"
    )
    proc = _run(["docker", "exec", CONTAINER_NAME, "python3", "-c", snippet], check=False)
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


def main() -> int:
    providers = _collect_providers()
    if not providers:
        print(f"No custom providers found in {SOURCE_ROOT} or {REPOS_FILE}")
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
