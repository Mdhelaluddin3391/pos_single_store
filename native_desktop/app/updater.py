"""Lightweight GitHub Releases version check for FinovaPOS Desktop."""
from __future__ import annotations

import platform
import re
import httpx

from . import APP_VERSION

GITHUB_REPO = "Mdhelaluddin3391/pos_single_store"
RELEASES_API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
RELEASES_PAGE_URL = f"https://github.com/{GITHUB_REPO}/releases/latest"


def _parse_semver(v: str) -> tuple[int, ...]:
    nums = [int(x) for x in re.findall(r"\d+", str(v or ""))[:4]]
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums)


def check_for_updates(timeout: float = 8.0) -> dict:
    """Query GitHub Releases API and compare latest tag against APP_VERSION."""
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"FinovaPOS/{APP_VERSION}",
    }
    resp = httpx.get(RELEASES_API_URL, headers=headers, timeout=timeout, follow_redirects=True)
    if resp.status_code != 200:
        raise RuntimeError(f"GitHub Releases returned HTTP {resp.status_code}")
    data = resp.json() or {}
    tag = str(data.get("tag_name") or "").strip()
    latest_ver = tag.lstrip("vV") or APP_VERSION
    cur_tuple = _parse_semver(APP_VERSION)
    lat_tuple = _parse_semver(latest_ver)
    is_newer = lat_tuple > cur_tuple

    # Pick OS-appropriate installer asset if available
    is_win = platform.system().lower() == "windows"
    download_url = str(data.get("html_url") or RELEASES_PAGE_URL)
    for asset in data.get("assets") or []:
        name = str(asset.get("name") or "").lower()
        url = str(asset.get("browser_download_url") or "")
        if not url:
            continue
        if is_win and (name.endswith(".exe") or name.endswith(".msi")):
            download_url = url
            break
        if (not is_win) and (name.endswith("-linux") or name.endswith(".deb") or name.endswith(".appimage") or name.endswith(".tar.gz")):
            download_url = url
            break

    return {
        "current_version": APP_VERSION,
        "latest_version": latest_ver,
        "tag_name": tag,
        "update_available": is_newer,
        "release_notes": str(data.get("body") or "").strip()[:1200],
        "download_url": download_url,
        "release_url": str(data.get("html_url") or RELEASES_PAGE_URL),
    }
