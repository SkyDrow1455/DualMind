"""GitHub Releases auto-updater for DualMind."""

from __future__ import annotations

import re
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from app.version import APP_NAME, GITHUB_REPO, __version__


@dataclass
class UpdateInfo:
    version: str
    tag_name: str
    download_url: str
    asset_name: str
    size_bytes: int
    html_url: str
    notes: str = ""


def parse_version(raw: str) -> tuple[int, ...]:
    """Parse a semantic version string like 'v1.2.3' or '1.2.3-beta' into integer tuples."""
    cleaned = raw.strip().lstrip("vV")
    nums = re.findall(r"\d+", cleaned)
    if not nums:
        return (0,)
    return tuple(int(n) for n in nums[:4])


def is_newer_version(remote_version: str, local_version: str = __version__) -> bool:
    r = parse_version(remote_version)
    l = parse_version(local_version)
    max_len = max(len(r), len(l))
    r_pad = r + (0,) * (max_len - len(r))
    l_pad = l + (0,) * (max_len - len(l))
    return r_pad > l_pad


def select_installer_asset(assets: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Pick the DualMind Windows Setup .exe from a GitHub Release assets list."""
    exe_assets = [
        a
        for a in assets
        if isinstance(a, dict)
        and str(a.get("name", "")).lower().endswith(".exe")
        and a.get("browser_download_url")
    ]
    if not exe_assets:
        return None
    # Prefer DualMind_Setup_*.exe
    for asset in exe_assets:
        name = str(asset.get("name", "")).lower()
        if "setup" in name and "dualmind" in name:
            return asset
    return exe_assets[0]


def check_for_update(
    *,
    repo: str = GITHUB_REPO,
    current_version: str = __version__,
    timeout: float = 3.5,
) -> UpdateInfo | None:
    """
    Query GitHub Releases API for the latest release.
    Returns UpdateInfo if a newer version with a Windows .exe installer exists,
    or None if already up to date, offline, or no releases are published yet.
    """
    if not repo or "/" not in repo:
        return None

    url = f"https://api.github.com/repos/{repo}/releases/latest"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"{APP_NAME}/{current_version}",
    }
    try:
        with httpx.Client(timeout=timeout, follow_redirects=True) as client:
            resp = client.get(url, headers=headers)
            if resp.status_code != 200:
                return None
            data = resp.json()
    except Exception:
        return None

    if data.get("draft") or data.get("prerelease"):
        return None

    tag = str(data.get("tag_name") or "").strip()
    if not tag or not is_newer_version(tag, current_version):
        return None

    asset = select_installer_asset(data.get("assets") or [])
    if asset is None:
        return None

    return UpdateInfo(
        version=tag.lstrip("vV"),
        tag_name=tag,
        download_url=str(asset["browser_download_url"]),
        asset_name=str(asset.get("name") or f"DualMind_Setup_{tag}.exe"),
        size_bytes=int(asset.get("size") or 0),
        html_url=str(data.get("html_url") or f"https://github.com/{repo}/releases/latest"),
        notes=str(data.get("body") or "")[:600],
    )


def download_installer(
    info: UpdateInfo,
    progress_cb: Callable[[float], None] | None = None,
    timeout: float = 120.0,
) -> Path:
    """Download the Setup .exe into a temp directory with streaming progress (0.0..1.0)."""
    update_dir = Path(tempfile.gettempdir()) / f"{APP_NAME}_Update"
    update_dir.mkdir(parents=True, exist_ok=True)
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", info.asset_name)
    dest = update_dir / safe_name

    headers = {"User-Agent": f"{APP_NAME}/{__version__}"}
    with httpx.Client(timeout=httpx.Timeout(timeout, connect=15.0), follow_redirects=True) as client:
        with client.stream("GET", info.download_url, headers=headers) as resp:
            resp.raise_for_status()
            total = int(resp.headers.get("content-length") or info.size_bytes or 0)
            downloaded = 0
            with dest.open("wb") as fh:
                for chunk in resp.iter_bytes(chunk_size=65536):
                    if not chunk:
                        continue
                    fh.write(chunk)
                    downloaded += len(chunk)
                    if progress_cb is not None and total > 0:
                        progress_cb(min(1.0, downloaded / total))

    if progress_cb is not None:
        progress_cb(1.0)
    return dest


def launch_silent_installer(installer_path: Path) -> None:
    """
    Launch the Inno Setup installer silently so it closes DualMind,
    installs the new version cleanly, and automatically relaunches DualMind.exe.
    """
    cmd = [
        str(installer_path),
        "/VERYSILENT",
        "/SUPPRESSMSGBOXES",
        "/NORESTART",
        "/CLOSEAPPLICATIONS",
        "/FORCECLOSEAPPLICATIONS",
    ]
    subprocess.Popen(cmd, close_fds=True)
