"""
Download queue and persistent history manager for TubeFlow.
Runs queued jobs sequentially on a background worker thread with per-job
cancellation, retry, and JSON history persistence.
"""

import json
import os
import queue
import threading
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Callable

from config import get_data_dir
from engine import CancelledError, DownloadEngine

MAX_HISTORY_ITEMS = 200


@dataclass
class DownloadJob:
    id: str
    url: str
    title: str
    download_dir: str
    mode: str = "mp4"
    quality: str = "En Yüksek Kalite"
    is_playlist: bool = False
    download_whole_playlist: bool = False
    status: str = "queued"  # queued | downloading | processing | completed | failed | cancelled
    percent: float = 0.0
    speed: str = ""
    eta: str = ""
    size: str = ""
    message: str = "Sırada bekliyor..."
    filepath: str | None = None
    created_at: str = field(default_factory=lambda: datetime.now().strftime("%Y-%m-%d %H:%M"))
    completed_at: str | None = None


class DownloadQueueManager:
    """Manages active download queue and persistent download history."""

    def __init__(
        self,
        engine: DownloadEngine,
        history_path: str | None = None,
        on_change: Callable[[], None] | None = None,
    ):
        self.engine = engine
        self.history_path = history_path or os.path.join(get_data_dir(), "history.json")
        self._on_change = on_change
        self._lock = threading.RLock()
        self._jobs: dict[str, DownloadJob] = {}
        self._job_order: list[str] = []
        self._cancel_events: dict[str, threading.Event] = {}
        self._work_queue: queue.Queue[str | None] = queue.Queue()
        self._history: list[dict] = self._load_history()
        self._stop_event = threading.Event()

        self._worker = threading.Thread(target=self._worker_loop, name="TubeFlowWorker", daemon=True)
        self._worker.start()

    def set_on_change(self, callback: Callable[[], None] | None):
        self._on_change = callback

    def _notify(self):
        if self._on_change:
            try:
                self._on_change()
            except Exception:
                pass

    def _load_history(self) -> list[dict]:
        if not os.path.exists(self.history_path):
            return []
        try:
            with open(self.history_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
                return data if isinstance(data, list) else []
        except Exception:
            return []

    def _save_history(self):
        os.makedirs(os.path.dirname(self.history_path), exist_ok=True)
        tmp_path = self.history_path + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(self._history[:MAX_HISTORY_ITEMS], fh, ensure_ascii=False, indent=2)
        os.replace(tmp_path, self.history_path)

    def add_job(
        self,
        url: str,
        title: str,
        download_dir: str,
        mode: str = "mp4",
        quality: str = "En Yüksek Kalite",
        is_playlist: bool = False,
        download_whole_playlist: bool = False,
    ) -> DownloadJob:
        job_id = str(uuid.uuid4())[:8]
        job = DownloadJob(
            id=job_id,
            url=url.strip(),
            title=title.strip() or url.strip(),
            download_dir=download_dir,
            mode=mode,
            quality=quality,
            is_playlist=is_playlist,
            download_whole_playlist=download_whole_playlist,
        )
        with self._lock:
            self._jobs[job_id] = job
            self._job_order.insert(0, job_id)
            self._cancel_events[job_id] = threading.Event()
        self._work_queue.put(job_id)
        self._notify()
        return job

    def get_jobs(self) -> list[DownloadJob]:
        with self._lock:
            return [self._jobs[jid] for jid in self._job_order if jid in self._jobs]

    def get_job(self, job_id: str) -> DownloadJob | None:
        with self._lock:
            return self._jobs.get(job_id)

    def has_active_jobs(self) -> bool:
        with self._lock:
            return any(j.status in ("queued", "downloading", "processing") for j in self._jobs.values())

    def cancel_job(self, job_id: str):
        with self._lock:
            job = self._jobs.get(job_id)
            ev = self._cancel_events.get(job_id)
            if not job or not ev:
                return
            ev.set()
            if job.status == "queued":
                job.status = "cancelled"
                job.message = "İptal edildi."
            elif job.status in ("downloading", "processing"):
                job.message = "İptal ediliyor..."
        self._notify()

    def retry_job(self, job_id: str):
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or job.status not in ("failed", "cancelled"):
                return
            job.status = "queued"
            job.percent = 0.0
            job.speed = ""
            job.eta = ""
            job.size = ""
            job.message = "Yeniden sıraya alındı..."
            self._cancel_events[job_id] = threading.Event()
        self._work_queue.put(job_id)
        self._notify()

    def remove_job(self, job_id: str):
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or job.status in ("downloading", "processing"):
                return
            if job.status == "queued" and job_id in self._cancel_events:
                self._cancel_events[job_id].set()
            self._jobs.pop(job_id, None)
            self._cancel_events.pop(job_id, None)
            if job_id in self._job_order:
                self._job_order.remove(job_id)
        self._notify()

    def clear_finished_jobs(self):
        with self._lock:
            finished_ids = [
                jid for jid, j in self._jobs.items()
                if j.status in ("completed", "failed", "cancelled")
            ]
            for jid in finished_ids:
                self._jobs.pop(jid, None)
                self._cancel_events.pop(jid, None)
                if jid in self._job_order:
                    self._job_order.remove(jid)
        self._notify()

    def get_history(self) -> list[dict]:
        with self._lock:
            return list(self._history)

    def clear_history(self):
        with self._lock:
            self._history = []
            self._save_history()
        self._notify()

    def remove_history_item(self, item_id: str):
        with self._lock:
            self._history = [h for h in self._history if h.get("id") != item_id]
            self._save_history()
        self._notify()

    def shutdown(self):
        self._stop_event.set()
        with self._lock:
            for ev in self._cancel_events.values():
                ev.set()
        self._work_queue.put(None)

    def _worker_loop(self):
        while not self._stop_event.is_set():
            try:
                job_id = self._work_queue.get(timeout=0.5)
            except queue.Empty:
                continue

            if job_id is None:
                break

            with self._lock:
                job = self._jobs.get(job_id)
                cancel_event = self._cancel_events.get(job_id)
                if not job or not cancel_event or cancel_event.is_set():
                    if job and job.status == "queued":
                        job.status = "cancelled"
                        job.message = "İptal edildi."
                    self._work_queue.task_done()
                    self._notify()
                    continue
                job.status = "downloading"
                job.message = "İndirme başlatılıyor..."
            self._notify()

            def progress_cb(data: dict, target_id: str = job_id):
                with self._lock:
                    target = self._jobs.get(target_id)
                    if not target:
                        return
                    target.status = data.get("status", "downloading")
                    target.percent = float(data.get("percent", 0.0))
                    target.speed = data.get("speed", "")
                    target.eta = data.get("eta", "")
                    target.size = data.get("size", "")
                    fname = data.get("filename", "")
                    if target.status == "processing":
                        target.message = f"Dönüştürülüyor / birleştiriliyor ({fname})..."
                    else:
                        target.message = f"İndiriliyor ({fname})..." if fname else "İndiriliyor..."
                self._notify()

            try:
                result = self.engine.download(
                    url=job.url,
                    download_dir=job.download_dir,
                    mode=job.mode,
                    quality=job.quality,
                    is_playlist=job.is_playlist,
                    download_whole_playlist=job.download_whole_playlist,
                    cancel_event=cancel_event,
                    progress_callback=progress_cb,
                )
                with self._lock:
                    job.status = "completed"
                    job.percent = 100.0
                    job.speed = ""
                    job.eta = ""
                    job.filepath = result.get("filepath")
                    if result.get("title") and job.title == job.url:
                        job.title = result["title"]
                    job.completed_at = datetime.now().strftime("%Y-%m-%d %H:%M")
                    job.message = "Tamamlandı!"
                    self._history.insert(0, asdict(job))
                    self._history = self._history[:MAX_HISTORY_ITEMS]
                    self._save_history()
            except CancelledError:
                with self._lock:
                    job.status = "cancelled"
                    job.speed = ""
                    job.eta = ""
                    job.message = "Kullanıcı tarafından iptal edildi."
            except Exception as err:
                with self._lock:
                    job.status = "failed"
                    job.speed = ""
                    job.eta = ""
                    job.message = str(err)
            finally:
                self._work_queue.task_done()
                self._notify()
