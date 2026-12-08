"""
Core YouTube downloader engine powered by yt-dlp.
Stateless per-call design with per-job threading.Event cancellation,
safe error-only typo suggestion, and playlist-aware output templates.
"""

import itertools
import json
import os
import re
import threading
import urllib.request
from typing import Callable

import yt_dlp

from config import setup_environment

MAX_TYPO_CANDIDATES = 16

VIDEO_ID_PATTERN = re.compile(
    r"(?:v=|/shorts/|/embed/|youtu\.be/|/v/|/live/)([a-zA-Z0-9_-]{11})"
)

DEFAULT_RESOLUTIONS = [
    "En Yüksek Kalite",
    "1080p (Full HD)",
    "720p (HD)",
    "480p",
    "360p",
]

AUDIO_BITRATES = [
    "320 kbps (Çok Yüksek)",
    "256 kbps (Yüksek)",
    "192 kbps (Standart)",
    "128 kbps (Küçük Boyut)",
]


class CancelledError(Exception):
    """Raised when a download is cancelled via its cancel_event."""


def format_duration(seconds: int | float | None) -> str:
    if not seconds:
        return "Bilinmiyor"
    total = int(seconds)
    minutes, sec = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{sec:02d}"
    return f"{minutes:02d}:{sec:02d}"


def format_views(views: int | None) -> str:
    if not views:
        return "Bilinmiyor"
    if views >= 1_000_000_000:
        return f"{views / 1_000_000_000:.1f} Mr izlenme"
    if views >= 1_000_000:
        return f"{views / 1_000_000:.1f} Mn izlenme"
    if views >= 1_000:
        return f"{views / 1_000:.1f} B izlenme"
    return f"{views} izlenme"


def format_speed(speed_bytes: float | None) -> str:
    if not speed_bytes:
        return "0 KB/s"
    if speed_bytes >= 1024 * 1024:
        return f"{speed_bytes / (1024 * 1024):.2f} MB/s"
    return f"{speed_bytes / 1024:.1f} KB/s"


def format_eta(seconds: int | float | None) -> str:
    if not seconds:
        return "--:--"
    minutes, sec = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{sec:02d}"
    return f"{minutes:02d}:{sec:02d}"


def format_size(num_bytes: int | float | None) -> str:
    if not num_bytes:
        return "0 MB"
    if num_bytes >= 1024 * 1024 * 1024:
        return f"{num_bytes / (1024 * 1024 * 1024):.2f} GB"
    return f"{num_bytes / (1024 * 1024):.1f} MB"


def extract_video_id(url: str) -> str | None:
    match = VIDEO_ID_PATTERN.search(url or "")
    return match.group(1) if match else None


def parse_max_height(quality: str) -> int | None:
    """Extract target maximum video height from a quality label."""
    if not quality or "En Yüksek" in quality:
        return None
    for token, height in (
        ("4K", 2160),
        ("2160", 2160),
        ("2K", 1440),
        ("1440", 1440),
        ("1080", 1080),
        ("720", 720),
        ("480", 480),
        ("360", 360),
        ("240", 240),
        ("144", 144),
    ):
        if token in quality:
            return height
    return None


def parse_audio_bitrate(quality: str) -> str:
    """Extract valid MP3 bitrate from a quality label."""
    for rate in ("320", "256", "192", "128"):
        if rate in (quality or ""):
            return rate
    return "320"


def build_format_string(mode: str, quality: str) -> str:
    if mode == "mp3":
        return "bestaudio/best"
    max_height = parse_max_height(quality)
    if max_height:
        return (
            f"bestvideo[height<={max_height}][ext=mp4]+bestaudio[ext=m4a]/"
            f"bestvideo[height<={max_height}]+bestaudio/"
            f"best[height<={max_height}]/best"
        )
    return "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best"


def build_output_template(download_dir: str, is_playlist: bool, download_whole_playlist: bool) -> str:
    """Only nest under a playlist folder when actually downloading a playlist."""
    if is_playlist and download_whole_playlist:
        return os.path.join(
            download_dir,
            "%(playlist_title,Çalma Listesi)s",
            "%(playlist_index)02d - %(title)s.%(ext)s",
        )
    return os.path.join(download_dir, "%(title)s.%(ext)s")


def friendly_error_message(err_msg: str) -> str:
    low = err_msg.lower()
    if "sign in to confirm" in low or "bot" in low:
        return (
            "YouTube bu video için bağlantıyı geçici olarak kısıtladı.\n"
            "Bağlantının tarayıcıda açıldığından emin olun veya bir süre sonra tekrar deneyin."
        )
    if "video unavailable" in low or "private video" in low:
        return "Bu video mevcut değil, gizli veya silinmiş. Bağlantıyı kontrol edin."
    if "ffmpeg" in low:
        return "FFmpeg bulunamadı veya dönüştürme sırasında hata verdi. FFmpeg kurulumunu kontrol edin."
    return err_msg


class DownloadEngine:
    """Thread-safe yt-dlp engine; holds no per-download mutable state."""

    def __init__(self):
        self.env = setup_environment()

    def get_base_ydl_opts(self) -> dict:
        opts = {
            "quiet": True,
            "no_warnings": True,
            "remote_components": ["ejs:github"],
            "extractor_args": {
                "youtube": {
                    "player_client": ["web_embedded", "mweb", "android"],
                }
            },
        }
        if self.env.get("ffmpeg_path"):
            opts["ffmpeg_location"] = self.env["ffmpeg_path"]
        return opts

    def try_suggest_corrected_url(self, url: str) -> str | None:
        """
        Called ONLY after an extraction failure to recover from l/I/1 or 0/O typos.
        Capped at MAX_TYPO_CANDIDATES so it never stalls on long combinations.
        """
        vid_id = extract_video_id(url)
        if not vid_id:
            return None

        substitutions = {
            "l": ("l", "I", "1"),
            "I": ("I", "l", "1"),
            "1": ("1", "l", "I"),
            "0": ("0", "O"),
            "O": ("O", "0"),
        }

        options = [substitutions.get(ch, (ch,)) for ch in vid_id]
        if all(len(opt) == 1 for opt in options):
            return None

        checked = 0
        for combo in itertools.product(*options):
            candidate_id = "".join(combo)
            if candidate_id == vid_id:
                continue
            checked += 1
            if checked > MAX_TYPO_CANDIDATES:
                break

            oembed_url = (
                f"https://www.youtube.com/oembed?"
                f"url=https://www.youtube.com/watch?v={candidate_id}&format=json"
            )
            try:
                req = urllib.request.Request(oembed_url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=2.0) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    if data.get("title"):
                        return f"https://www.youtube.com/watch?v={candidate_id}"
            except Exception:
                continue

        return None

    def fetch_info(self, url: str) -> dict:
        """Extract metadata for a video or playlist without downloading."""
        ydl_opts = self.get_base_ydl_opts()
        ydl_opts.update({
            "skip_download": True,
            "extract_flat": "in_playlist",
        })

        corrected_url = None
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=False)
        except Exception as primary_err:
            corrected_url = self.try_suggest_corrected_url(url)
            if not corrected_url:
                raise RuntimeError(friendly_error_message(str(primary_err))) from primary_err
            try:
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    info = ydl.extract_info(corrected_url, download=False)
            except Exception as retry_err:
                raise RuntimeError(friendly_error_message(str(retry_err))) from retry_err

        if not info:
            raise ValueError("Video bilgileri alınamadı.")

        is_playlist = info.get("_type") == "playlist" or "entries" in info
        if is_playlist:
            entries = [e for e in (info.get("entries") or []) if e]
            count = len(entries)
            first_thumb = ""
            if entries and isinstance(entries[0], dict):
                first_thumb = entries[0].get("thumbnail") or ""
                if not first_thumb and entries[0].get("thumbnails"):
                    first_thumb = entries[0]["thumbnails"][-1].get("url", "")
            return {
                "is_playlist": True,
                "title": info.get("title") or "Çalma Listesi",
                "uploader": info.get("uploader") or info.get("channel") or "Çeşitli Sanatçılar",
                "playlist_count": count,
                "duration_str": f"{count} video",
                "views_str": "Çalma Listesi",
                "thumbnail_url": first_thumb or info.get("thumbnail") or "",
                "available_resolutions": list(DEFAULT_RESOLUTIONS),
                "corrected_url": corrected_url,
            }

        heights = {
            f["height"]
            for f in info.get("formats", [])
            if isinstance(f.get("height"), int) and f["height"] >= 144
        }
        res_options = ["En Yüksek Kalite"]
        for h in sorted(heights, reverse=True):
            if h >= 2160:
                label = f"4K ({h}p)"
            elif h >= 1440:
                label = f"2K ({h}p)"
            elif h >= 1080:
                label = "1080p (Full HD)"
            elif h >= 720:
                label = "720p (HD)"
            else:
                label = f"{h}p"
            if label not in res_options:
                res_options.append(label)

        if len(res_options) == 1:
            res_options = list(DEFAULT_RESOLUTIONS)

        return {
            "is_playlist": False,
            "title": info.get("title") or "Bilinmeyen Başlık",
            "uploader": info.get("uploader") or info.get("channel") or "Bilinmeyen Kanal",
            "playlist_count": 1,
            "duration_str": format_duration(info.get("duration")),
            "views_str": format_views(info.get("view_count")),
            "thumbnail_url": info.get("thumbnail") or "",
            "available_resolutions": res_options,
            "corrected_url": corrected_url,
        }

    def download(
        self,
        url: str,
        download_dir: str,
        mode: str = "mp4",
        quality: str = "En Yüksek Kalite",
        is_playlist: bool = False,
        download_whole_playlist: bool = False,
        cancel_event: threading.Event | None = None,
        progress_callback: Callable[[dict], None] | None = None,
    ) -> dict:
        """
        Execute a synchronous download. Returns {'filepath': str | None, 'title': str}.
        Raises CancelledError on user cancel, or RuntimeError on failure.
        """
        os.makedirs(download_dir, exist_ok=True)
        final_filepath: dict[str, str | None] = {"path": None}

        def check_cancelled():
            if cancel_event and cancel_event.is_set():
                raise CancelledError("İndirme kullanıcı tarafından iptal edildi.")

        def yt_progress_hook(d: dict):
            check_cancelled()
            status = d.get("status")
            if status == "downloading":
                downloaded = d.get("downloaded_bytes") or 0
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                percent = 0.0
                if total > 0:
                    percent = min(100.0, (downloaded / total) * 100.0)
                elif "_percent_str" in d:
                    try:
                        percent = float(re.sub(r"[^\d.]", "", d["_percent_str"]))
                    except ValueError:
                        percent = 0.0

                size_str = f"{format_size(downloaded)} / {format_size(total)}" if total else format_size(downloaded)
                if progress_callback:
                    progress_callback({
                        "status": "downloading",
                        "percent": percent,
                        "speed": format_speed(d.get("speed")),
                        "eta": format_eta(d.get("eta")),
                        "size": size_str,
                        "filename": os.path.basename(d.get("filename", "")),
                    })
            elif status == "finished":
                final_filepath["path"] = d.get("filename")
                if progress_callback:
                    progress_callback({
                        "status": "processing",
                        "percent": 100.0,
                        "speed": "",
                        "eta": "",
                        "size": "",
                        "filename": os.path.basename(d.get("filename", "")),
                    })

        def yt_postprocessor_hook(d: dict):
            check_cancelled()
            if d.get("status") == "finished":
                info_dict = d.get("info_dict") or {}
                fp = info_dict.get("filepath") or d.get("filepath")
                if fp:
                    final_filepath["path"] = fp

        ydl_opts = self.get_base_ydl_opts()
        ydl_opts.update({
            "outtmpl": build_output_template(download_dir, is_playlist, download_whole_playlist),
            "format": build_format_string(mode, quality),
            "progress_hooks": [yt_progress_hook],
            "postprocessor_hooks": [yt_postprocessor_hook],
        })

        if not (is_playlist and download_whole_playlist):
            ydl_opts["noplaylist"] = True

        if mode == "mp3":
            ydl_opts["postprocessors"] = [{
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": parse_audio_bitrate(quality),
            }]
        else:
            ydl_opts["merge_output_format"] = "mp4"

        check_cancelled()
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=True)
        except CancelledError:
            raise
        except Exception as err:
            if cancel_event and cancel_event.is_set():
                raise CancelledError("İndirme kullanıcı tarafından iptal edildi.") from err
            raise RuntimeError(friendly_error_message(str(err))) from err

        title = (info or {}).get("title") or os.path.basename(final_filepath["path"] or "") or url
        return {
            "filepath": final_filepath["path"],
            "title": title,
        }
