#!/usr/bin/env python3
"""Sync custom Music Assistant providers from GitHub Releases and local folders.

Reads GitHub repository URLs from /share/ma_custom_providers/repos.txt (one per
line), checks each repo's latest GitHub Release, downloads and extracts it into
/share/ma_custom_providers/.repos/<repo>/, discovers every provider directory
containing manifest.json, and syncs it into Music Assistant.

Safe to run repeatedly (on HA boot or after MA updates). Only restarts the
Music Assistant container when a provider file actually changed.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

SOURCE_ROOT = Path("/share/ma_custom_providers")
REPOS_FILE = SOURCE_ROOT / "repos.txt"
REPOS_CACHE_DIR = SOURCE_ROOT / ".repos"
CONTAINER_NAME = "addon_d5369777_music_assistant"
CONTAINER_PROVIDERS_DIR = "/data/providers"
IGNORED_NAMES = {"__pycache__", ".git", ".DS_Store", "Thumbs.db"}
GITHUB_REPO_RE = re.compile(
    r"^https?://github\.com/([^/]+)/([^/]+?)(?:\.git)?/?$"
)
GITHUB_API_TIMEOUT = 30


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


def _parse_github_slug(url: str) -> tuple[str, str] | None:
    match = GITHUB_REPO_RE.match(url.strip())
    if not match:
        return None
    return match.group(1), match.group(2)


def _fetch_latest_release(owner: str, repo: str) -> dict[str, object] | None:
    api_url = f"https://api.github.com/repos/{owner}/{repo}/releases/latest"
    req = urllib.request.Request(
        api_url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "ma-custom-provider-sync/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=GITHUB_API_TIMEOUT) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            print(f"[warn] No published release found for {owner}/{repo}; skipping")
            return None
        print(f"[warn] Failed to check release for {owner}/{repo}: HTTP {exc.code}")
        return None
    except Exception as exc:
        print(f"[warn] Failed to check release for {owner}/{repo}: {exc}")
        return None


def _select_download_url(release: dict[str, object]) -> str | None:
    assets = release.get("assets")
    if isinstance(assets, list):
        for asset in assets:
            if not isinstance(asset, dict):
                continue
            name = str(asset.get("name") or "")
            if name.lower().endswith(".zip") and asset.get("browser_download_url"):
                return str(asset["browser_download_url"])
    zipball = release.get("zipball_url")
    return str(zipball) if zipball else None


def _extract_release_zip(data: bytes, target_dir: Path) -> None:
    if target_dir.exists():
        shutil.rmtree(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        archive.extractall(target_dir)

    # GitHub zipballs wrap contents inside a single top-level folder.
    entries = [p for p in target_dir.iterdir() if p.name not in IGNORED_NAMES]
    if len(entries) == 1 and entries[0].is_dir():
        wrapper = entries[0]
        for child in list(wrapper.iterdir()):
            shutil.move(str(child), str(target_dir / child.name))
        wrapper.rmdir()


def _sync_github_release(url: str) -> Path | None:
    slug = _parse_github_slug(url)
    if slug is None:
        print(f"[warn] Unsupported repo URL (expected GitHub URL): {url}")
        return None

    owner, repo = slug
    release = _fetch_latest_release(owner, repo)
    if release is None:
        return None

    tag = str(release.get("tag_name") or "").strip()
    if not tag:
        print(f"[warn] Latest release for {owner}/{repo} has no tag_name; skipping")
        return None

    REPOS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    target_dir = REPOS_CACHE_DIR / repo
    tag_file = REPOS_CACHE_DIR / f"{repo}.tag"
    installed_tag = tag_file.read_text(encoding="utf-8").strip() if tag_file.is_file() else ""
    if installed_tag == tag and target_dir.is_dir():
        print(f"[release] {owner}/{repo} is already at {tag}")
        return target_dir

    download_url = _select_download_url(release)
    if not download_url:
        print(f"[warn] No zip asset or zipball URL for {owner}/{repo} ({tag})")
        return None

    print(f"[release] Downloading {owner}/{repo} {tag}")
    req = urllib.request.Request(
        download_url,
        headers={"User-Agent": "ma-custom-provider-sync/1.0"},
    )
    try:
        with urllib.request.urlopen(req, timeout=GITHUB_API_TIMEOUT) as resp:
            data = resp.read()
        _extract_release_zip(data, target_dir)
        tag_file.write_text(f"{tag}\n", encoding="utf-8")
    except Exception as exc:
        print(f"[warn] Failed to download/extract {owner}/{repo} {tag}: {exc}")
        return None

    return target_dir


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
        repo_dir = _sync_github_release(url)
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
