from dataclasses import dataclass
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request


GITHUB_REPO = "ssuzzukki/artnet_sender"
LATEST_RELEASE_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
ASSET_NAME = "artnet_sender.exe"


class UpdateError(RuntimeError):
    """Raised when checking, downloading, or applying an update fails."""


@dataclass(frozen=True)
class ReleaseInfo:
    version: str
    tag_name: str
    download_url: str
    asset_name: str
    asset_size: int | None
    html_url: str
    notes: str = ""


def parse_version(version_str):
    if not isinstance(version_str, str):
        raise UpdateError("Version must be a string.")
    match = re.match(r"^[vV]?(\d+(?:\.\d+)*)$", version_str.strip())
    if not match:
        raise UpdateError(f"Invalid version format: {version_str!r}")
    return tuple(int(part) for part in match.group(1).split("."))


def is_newer_version(latest, current):
    latest_parts = list(parse_version(latest))
    current_parts = list(parse_version(current))
    max_len = max(len(latest_parts), len(current_parts))
    latest_parts.extend([0] * (max_len - len(latest_parts)))
    current_parts.extend([0] * (max_len - len(current_parts)))
    return tuple(latest_parts) > tuple(current_parts)


def parse_release_payload(payload):
    if not isinstance(payload, dict):
        raise UpdateError("Unexpected release response format.")

    tag_name = str(payload.get("tag_name") or "").strip()
    if not tag_name:
        raise UpdateError("Latest release does not contain a tag_name.")

    parse_version(tag_name)
    normalized_version = tag_name.lstrip("vV")

    assets = payload.get("assets")
    if not isinstance(assets, list):
        raise UpdateError("Latest release does not contain an assets list.")

    selected = None
    for asset in assets:
        if isinstance(asset, dict) and asset.get("name") == ASSET_NAME:
            selected = asset
            break

    if selected is None:
        for asset in assets:
            name = asset.get("name") if isinstance(asset, dict) else None
            if isinstance(name, str) and name.lower().endswith(".exe"):
                selected = asset
                break

    if selected is None:
        raise UpdateError(f"No '{ASSET_NAME}' asset found in release {tag_name}.")

    download_url = str(selected.get("browser_download_url") or "").strip()
    if not download_url.startswith("https://"):
        raise UpdateError("Release asset download URL must use HTTPS.")

    raw_size = selected.get("size")
    asset_size = raw_size if isinstance(raw_size, int) and not isinstance(raw_size, bool) else None

    return ReleaseInfo(
        version=normalized_version,
        tag_name=tag_name,
        download_url=download_url,
        asset_name=str(selected.get("name") or ASSET_NAME),
        asset_size=asset_size,
        html_url=str(payload.get("html_url") or f"https://github.com/{GITHUB_REPO}/releases"),
        notes=str(payload.get("body") or "").strip(),
    )


def fetch_latest_release(current_version="0.0.0", timeout=10):
    request = urllib.request.Request(
        LATEST_RELEASE_API,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"artnet-sender/{current_version}",
        },
    )

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise UpdateError("No published release was found on GitHub yet.") from exc
        raise UpdateError(f"GitHub API returned HTTP {exc.code}.") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise UpdateError(f"Failed to contact GitHub: {exc}") from exc
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UpdateError("Failed to parse GitHub release response.") from exc

    return parse_release_payload(payload)


def download_executable(url, dest_path, expected_size=None, timeout=60, progress_callback=None):
    if not url.startswith("https://"):
        raise UpdateError("Download URL must use HTTPS.")

    part_path = f"{dest_path}.part"
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "artnet-sender-updater"},
    )

    total_bytes = 0
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response, open(part_path, "wb") as out:
            if expected_size is None:
                headers = getattr(response, "headers", None)
                header_len = headers.get("Content-Length") if headers else None
                if header_len and header_len.isdigit():
                    expected_size = int(header_len)

            while True:
                chunk = response.read(65536)
                if not chunk:
                    break
                out.write(chunk)
                total_bytes += len(chunk)
                if progress_callback is not None:
                    progress_callback(total_bytes, expected_size)

        if total_bytes == 0:
            raise UpdateError("Downloaded update file is empty.")
        if expected_size is not None and total_bytes != expected_size:
            raise UpdateError(
                f"Downloaded size mismatch (expected {expected_size} bytes, got {total_bytes} bytes)."
            )

        with open(part_path, "rb") as check_file:
            magic = check_file.read(2)
        if magic != b"MZ":
            raise UpdateError("Downloaded file is not a valid Windows executable.")

        os.replace(part_path, dest_path)
    except UpdateError:
        _remove_if_exists(part_path)
        raise
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        _remove_if_exists(part_path)
        raise UpdateError(f"Failed to download update: {exc}") from exc

    return dest_path


def _remove_if_exists(path):
    try:
        if os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def is_frozen_executable():
    return bool(getattr(sys, "frozen", False))


def create_windows_updater_script(script_dir=None, pid=None):
    target_dir = script_dir or tempfile.gettempdir()
    pid_value = os.getpid() if pid is None else pid
    script_path = os.path.join(target_dir, f"artnet_sender_update_{pid_value}.ps1")
    script_content = (
        "param(\n"
        "    [string]$Target,\n"
        "    [string]$Source,\n"
        "    [int]$ParentPid\n"
        ")\n"
        "Wait-Process -Id $ParentPid -Timeout 15 -ErrorAction SilentlyContinue\n"
        "Start-Sleep -Milliseconds 500\n"
        "$targetDir = Split-Path -Parent $Target\n"
        "Get-ChildItem Env: | Where-Object {\n"
        "    $_.Name -like '_MEIPASS*' -or $_.Name -like '_PYI_*' -or $_.Name -in @('TCL_LIBRARY', 'TK_LIBRARY')\n"
        "} | ForEach-Object {\n"
        "    Remove-Item -Path ('Env:' + $_.Name) -ErrorAction SilentlyContinue\n"
        "}\n"
        "$env:PYINSTALLER_RESET_ENVIRONMENT = '1'\n"
        "for ($i = 0; $i -lt 30; $i++) {\n"
        "    try {\n"
        "        Move-Item -LiteralPath $Source -Destination $Target -Force -ErrorAction Stop\n"
        "        Start-Process -FilePath $Target -WorkingDirectory $targetDir\n"
        "        Remove-Item -LiteralPath $MyInvocation.MyCommand.Path -Force -ErrorAction SilentlyContinue\n"
        "        exit 0\n"
        "    } catch {\n"
        "        Start-Sleep -Milliseconds 300\n"
        "    }\n"
        "}\n"
        "exit 1\n"
    )
    with open(script_path, "w", encoding="utf-8-sig") as file:
        file.write(script_content)
    return script_path


def _is_pyinstaller_temp_path(entry, meipass):
    normalized = os.path.normcase(os.path.normpath(entry.strip()))
    if not normalized:
        return False
    if meipass:
        meipass_norm = os.path.normcase(os.path.normpath(meipass))
        if normalized == meipass_norm or normalized.startswith(meipass_norm + os.sep):
            return True
    base_name = os.path.basename(normalized)
    return base_name.startswith("_mei")


def _build_clean_env():
    env = os.environ.copy()
    meipass = getattr(sys, "_MEIPASS", None)
    for key in list(env.keys()):
        if (
            key.startswith("_MEIPASS")
            or key.startswith("_PYI_")
            or key in ("TCL_LIBRARY", "TK_LIBRARY")
        ):
            env.pop(key, None)

    path_value = env.get("PATH")
    if path_value:
        cleaned_entries = [
            entry
            for entry in path_value.split(os.pathsep)
            if not _is_pyinstaller_temp_path(entry, meipass)
        ]
        env["PATH"] = os.pathsep.join(cleaned_entries)

    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return env


def launch_windows_updater(current_exe, new_exe, parent_pid=None):
    if os.name != "nt":
        raise UpdateError("Automatic self-update is only supported on Windows.")

    pid_value = os.getpid() if parent_pid is None else parent_pid
    script_path = create_windows_updater_script(pid=pid_value)
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    target_dir = os.path.dirname(os.path.abspath(current_exe))

    try:
        subprocess.Popen(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-WindowStyle",
                "Hidden",
                "-File",
                script_path,
                "-Target",
                current_exe,
                "-Source",
                new_exe,
                "-ParentPid",
                str(pid_value),
            ],
            cwd=target_dir,
            creationflags=creation_flags,
            close_fds=True,
            env=_build_clean_env(),
        )
    except OSError as exc:
        _remove_if_exists(script_path)
        raise UpdateError(f"Failed to launch updater process: {exc}") from exc

    return script_path
