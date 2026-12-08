import os
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from engine import (
    CancelledError,
    DownloadEngine,
    MAX_TYPO_CANDIDATES,
    build_format_string,
    build_output_template,
    extract_video_id,
    parse_audio_bitrate,
    parse_max_height,
)
from mobile_server import cleanup_stale_temp_dirs, create_mobile_app
from queue_manager import DownloadQueueManager


class FakeEngine:
    """Deterministic fake engine for queue & server tests."""

    def __init__(self, fail_once=False, delay=0.05):
        self.fail_once = fail_once
        self.delay = delay
        self.calls = 0

    def fetch_info(self, url):
        return {
            "is_playlist": False,
            "title": "Test Video",
            "uploader": "Test Channel",
            "playlist_count": 1,
            "duration_str": "03:20",
            "views_str": "1.2 B izlenme",
            "thumbnail_url": "",
            "available_resolutions": ["En Yüksek Kalite", "1080p (Full HD)"],
            "corrected_url": None,
        }

    def download(
        self,
        url,
        download_dir,
        mode="mp4",
        quality="En Yüksek Kalite",
        is_playlist=False,
        download_whole_playlist=False,
        cancel_event=None,
        progress_callback=None,
    ):
        self.calls += 1
        if progress_callback:
            progress_callback({"status": "downloading", "percent": 50.0, "speed": "2.0 MB/s", "eta": "00:02", "size": "5 MB / 10 MB", "filename": "test.mp4"})
        time.sleep(self.delay)
        if cancel_event and cancel_event.is_set():
            raise CancelledError("İptal edildi")
        if self.fail_once and self.calls == 1:
            raise RuntimeError("Ağ hatası")
        out = os.path.join(download_dir, f"test.{mode}")
        with open(out, "wb") as fh:
            fh.write(b"fake-media-bytes")
        return {"filepath": out, "title": "Test Video"}


class EngineTests(unittest.TestCase):
    def test_extract_video_id_formats(self):
        self.assertEqual(extract_video_id("https://www.youtube.com/watch?v=dQw4w9WgXcQ"), "dQw4w9WgXcQ")
        self.assertEqual(extract_video_id("https://youtu.be/dQw4w9WgXcQ?t=10"), "dQw4w9WgXcQ")
        self.assertEqual(extract_video_id("https://youtube.com/shorts/dQw4w9WgXcQ"), "dQw4w9WgXcQ")
        self.assertIsNone(extract_video_id("https://example.com/not-youtube"))

    def test_single_video_never_uses_playlist_subfolder(self):
        tmpl = build_output_template("C:/dl", is_playlist=False, download_whole_playlist=True)
        self.assertEqual(tmpl, os.path.join("C:/dl", "%(title)s.%(ext)s"))

        pl_tmpl = build_output_template("C:/dl", is_playlist=True, download_whole_playlist=True)
        self.assertIn("%(playlist_title,Çalma Listesi)s", pl_tmpl)

    def test_quality_and_format_strings(self):
        self.assertEqual(parse_max_height("4K (2160p)"), 2160)
        self.assertEqual(parse_max_height("1080p (Full HD)"), 1080)
        self.assertIsNone(parse_max_height("En Yüksek Kalite"))
        self.assertEqual(parse_audio_bitrate("192 kbps (Standart)"), "192")
        self.assertEqual(build_format_string("mp3", "320"), "bestaudio/best")
        self.assertIn("height<=720", build_format_string("mp4", "720p (HD)"))

    def test_typo_suggestion_is_capped(self):
        engine = DownloadEngine()
        calls = 0

        def fake_urlopen(*_args, **_kwargs):
            nonlocal calls
            calls += 1
            raise OSError("404")

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = engine.try_suggest_corrected_url("https://youtu.be/lllllllllll")
        self.assertIsNone(res)
        self.assertEqual(calls, MAX_TYPO_CANDIDATES)


class QueueManagerTests(unittest.TestCase):
    def test_enqueue_complete_and_persist_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            hist_path = os.path.join(tmp, "history.json")
            qm = DownloadQueueManager(FakeEngine(), history_path=hist_path)
            try:
                job = qm.add_job("https://youtu.be/dQw4w9WgXcQ", "Test Video", tmp, mode="mp4")
                deadline = time.time() + 3.0
                while time.time() < deadline and qm.get_job(job.id).status != "completed":
                    time.sleep(0.02)
                self.assertEqual(qm.get_job(job.id).status, "completed")
                self.assertEqual(len(qm.get_history()), 1)
                self.assertTrue(os.path.exists(hist_path))

                # Reload from disk
                qm2 = DownloadQueueManager(FakeEngine(), history_path=hist_path)
                try:
                    self.assertEqual(len(qm2.get_history()), 1)
                    self.assertEqual(qm2.get_history()[0]["title"], "Test Video")
                finally:
                    qm2.shutdown()
            finally:
                qm.shutdown()

    def test_retry_after_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            qm = DownloadQueueManager(FakeEngine(fail_once=True), history_path=os.path.join(tmp, "h.json"))
            try:
                job = qm.add_job("https://youtu.be/dQw4w9WgXcQ", "Retry Video", tmp)
                deadline = time.time() + 3.0
                while time.time() < deadline and qm.get_job(job.id).status != "failed":
                    time.sleep(0.02)
                self.assertEqual(qm.get_job(job.id).status, "failed")

                qm.retry_job(job.id)
                deadline = time.time() + 3.0
                while time.time() < deadline and qm.get_job(job.id).status != "completed":
                    time.sleep(0.02)
                self.assertEqual(qm.get_job(job.id).status, "completed")
            finally:
                qm.shutdown()

    def test_cancel_active_job(self):
        with tempfile.TemporaryDirectory() as tmp:
            qm = DownloadQueueManager(FakeEngine(delay=0.25), history_path=os.path.join(tmp, "h.json"))
            try:
                job = qm.add_job("https://youtu.be/dQw4w9WgXcQ", "Cancel Video", tmp)
                time.sleep(0.05)
                qm.cancel_job(job.id)
                deadline = time.time() + 3.0
                while time.time() < deadline and qm.get_job(job.id).status != "cancelled":
                    time.sleep(0.02)
                self.assertEqual(qm.get_job(job.id).status, "cancelled")
            finally:
                qm.shutdown()


class MobileServerTests(unittest.TestCase):
    def test_mobile_api_info_download_and_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Create a stale folder to test cleanup
            stale_dir = os.path.join(tmp, "stale-job")
            os.makedirs(stale_dir)
            old_ts = time.time() - 7200
            os.utime(stale_dir, (old_ts, old_ts))

            cleanup_stale_temp_dirs(tmp, max_age_seconds=3600)
            self.assertFalse(os.path.exists(stale_dir))

            flask_app, _ = create_mobile_app(FakeEngine(delay=0.02), tmp)
            client = flask_app.test_client()

            r_home = client.get("/")
            self.assertEqual(r_home.status_code, 200)

            r_bad = client.get("/api/info")
            self.assertEqual(r_bad.status_code, 400)

            r_info = client.get("/api/info?url=https://youtu.be/dQw4w9WgXcQ")
            self.assertEqual(r_info.status_code, 200)
            self.assertTrue(r_info.get_json()["success"])

            r_dl = client.post("/api/download", json={"url": "https://youtu.be/dQw4w9WgXcQ", "mode": "mp4", "quality": "720p (HD)"})
            self.assertEqual(r_dl.status_code, 200)
            task_id = r_dl.get_json()["task_id"]

            deadline = time.time() + 3.0
            status = ""
            while time.time() < deadline and status != "completed":
                status = client.get(f"/api/progress/{task_id}").get_json()["status"]
                time.sleep(0.02)
            self.assertEqual(status, "completed")

            with client.get(f"/api/file/{task_id}") as r_file:
                self.assertEqual(r_file.status_code, 200)
                self.assertEqual(r_file.data, b"fake-media-bytes")


if __name__ == "__main__":
    unittest.main()
