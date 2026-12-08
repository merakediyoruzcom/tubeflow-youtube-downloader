"""
Environment and path configuration for TubeFlow YouTube Downloader.
Detects FFmpeg and Deno in local, portable, and WinGet installations.
"""

import glob
import os
import sys


def get_app_dir() -> str:
    """Return the application directory (handles both script and PyInstaller modes)."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def get_bundle_dir() -> str:
    """Return the bundled resources directory (_MEIPASS in PyInstaller 6+ or app_dir)."""
    return getattr(sys, "_MEIPASS", get_app_dir())


def get_data_dir() -> str:
    """Return directory for persistent app data (history.json, temp mobile files)."""
    data_dir = os.path.join(get_app_dir(), "data")
    os.makedirs(data_dir, exist_ok=True)
    return data_dir


def get_default_download_dir() -> str:
    """Return the user's Downloads folder, creating it if missing."""
    downloads = os.path.join(os.path.expanduser("~"), "Downloads")
    if not os.path.exists(downloads):
        try:
            os.makedirs(downloads, exist_ok=True)
        except OSError:
            return os.path.expanduser("~")
    return downloads


def _find_binary_dir(exe_name: str, app_dir: str, winget_pattern: str, extra_paths: list[str]) -> str | None:
    """Locate a binary directory across app folder, PATH, WinGet, and fallback locations."""
    candidates = [os.path.join(app_dir, "bin"), app_dir]
    for path in candidates:
        if os.path.exists(os.path.join(path, exe_name)):
            return path

    # Already on PATH?
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if entry and os.path.exists(os.path.join(entry, exe_name)):
            return entry

    local_app_data = os.environ.get("LOCALAPPDATA", "")
    if local_app_data:
        packages_dir = os.path.join(local_app_data, "Microsoft", "WinGet", "Packages")
        matches = glob.glob(os.path.join(packages_dir, winget_pattern, "**", exe_name), recursive=True)
        if matches:
            return os.path.dirname(matches[0])

    for path in extra_paths:
        if path and os.path.exists(os.path.join(path, exe_name)):
            return path

    return None


def setup_environment() -> dict[str, str | None]:
    """Detect FFmpeg and Deno and inject them into PATH if needed."""
    app_dir = get_app_dir()
    local_app_data = os.environ.get("LOCALAPPDATA", "")

    ffmpeg_bin = _find_binary_dir(
        "ffmpeg.exe",
        app_dir,
        "*FFmpeg*",
        [r"C:\ffmpeg\bin", os.path.join(local_app_data, "Programs", "ffmpeg", "bin")],
    )
    deno_bin = _find_binary_dir(
        "deno.exe",
        app_dir,
        "*Deno*",
        [os.path.join(os.path.expanduser("~"), ".deno", "bin")],
    )

    path_entries = os.environ.get("PATH", "").split(os.pathsep)
    for binary_dir in (ffmpeg_bin, deno_bin):
        if binary_dir and binary_dir not in path_entries:
            os.environ["PATH"] = binary_dir + os.pathsep + os.environ.get("PATH", "")

    return {
        "app_dir": app_dir,
        "ffmpeg_path": ffmpeg_bin,
        "deno_path": deno_bin,
    }
