"""
Embedded Mobile Web Server for TubeFlow.
Runs inside the desktop app as a clean daemon thread (using Werkzeug's make_server)
with per-task cancellation and automatic temp directory cleanup.
"""

import io
import os
import shutil
import socket
import threading
import time
import uuid

import qrcode
from flask import Flask, jsonify, render_template, request, send_file
from werkzeug.serving import make_server

from config import get_bundle_dir, get_data_dir
from engine import CancelledError, DownloadEngine

TEMP_TTL_SECONDS = 3600  # Clean up temp downloads older than 1 hour


def get_local_ip() -> str:
    """Detect local IPv4 address on the Wi-Fi / LAN network."""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(0.5)
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        sock.close()
        return ip
    except Exception:
        return "127.0.0.1"


def cleanup_stale_temp_dirs(temp_root: str, max_age_seconds: int = TEMP_TTL_SECONDS):
    """Remove temporary mobile download folders older than max_age_seconds."""
    if not os.path.isdir(temp_root):
        return
    now = time.time()
    for name in os.listdir(temp_root):
        path = os.path.join(temp_root, name)
        if not os.path.isdir(path):
            continue
        try:
            if now - os.path.getmtime(path) >= max_age_seconds:
                shutil.rmtree(path, ignore_errors=True)
        except OSError:
            pass


def create_mobile_app(engine: DownloadEngine, temp_dir: str) -> tuple[Flask, dict]:
    """Create the Flask app and task state dictionary."""
    template_folder = os.path.join(get_bundle_dir(), "templates")
    flask_app = Flask(__name__, template_folder=template_folder)
    os.makedirs(temp_dir, exist_ok=True)
    cleanup_stale_temp_dirs(temp_dir)

    lock = threading.Lock()
    tasks: dict[str, dict] = {}
    cancel_events: dict[str, threading.Event] = {}

    @flask_app.route("/")
    def index():
        return render_template("index.html")

    @flask_app.route("/api/info")
    def get_info():
        url = request.args.get("url", "").strip()
        if not url:
            return jsonify({"success": False, "error": "URL boş bırakılamaz."}), 400
        try:
            info = engine.fetch_info(url)
            return jsonify({"success": True, **info})
        except Exception as err:
            return jsonify({"success": False, "error": str(err)}), 400

    @flask_app.route("/api/download", methods=["POST"])
    def start_download():
        cleanup_stale_temp_dirs(temp_dir)
        data = request.get_json(silent=True) or {}
        url = (data.get("url") or "").strip()
        mode = data.get("mode", "mp4")
        quality = data.get("quality", "En Yüksek Kalite")

        if not url:
            return jsonify({"success": False, "error": "Bağlantı gerekli."}), 400
        if mode not in ("mp4", "mp3"):
            return jsonify({"success": False, "error": "Geçersiz format."}), 400

        task_id = str(uuid.uuid4())
        task_dir = os.path.join(temp_dir, task_id)
        os.makedirs(task_dir, exist_ok=True)
        cancel_event = threading.Event()

        with lock:
            tasks[task_id] = {
                "status": "starting",
                "percent": 0.0,
                "speed": "",
                "eta": "",
                "size": "",
                "filepath": None,
                "message": "Başlatılıyor...",
            }
            cancel_events[task_id] = cancel_event

        def worker():
            def progress_cb(d: dict):
                with lock:
                    t = tasks.get(task_id)
                    if not t:
                        return
                    t["status"] = d.get("status", "downloading")
                    t["percent"] = d.get("percent", 0.0)
                    t["speed"] = d.get("speed", "")
                    t["eta"] = d.get("eta", "")
                    t["size"] = d.get("size", "")

            try:
                result = engine.download(
                    url=url,
                    download_dir=task_dir,
                    mode=mode,
                    quality=quality,
                    is_playlist=False,
                    download_whole_playlist=False,
                    cancel_event=cancel_event,
                    progress_callback=progress_cb,
                )
                filepath = result.get("filepath")
                if not filepath or not os.path.exists(filepath):
                    files = [
                        os.path.join(task_dir, f)
                        for f in os.listdir(task_dir)
                        if os.path.isfile(os.path.join(task_dir, f))
                    ]
                    filepath = files[0] if files else None

                with lock:
                    if filepath:
                        tasks[task_id]["filepath"] = filepath
                        tasks[task_id]["status"] = "completed"
                        tasks[task_id]["percent"] = 100.0
                        tasks[task_id]["message"] = "Tamamlandı!"
                    else:
                        tasks[task_id]["status"] = "error"
                        tasks[task_id]["message"] = "İndirilen dosya bulunamadı."
            except CancelledError:
                with lock:
                    tasks[task_id]["status"] = "cancelled"
                    tasks[task_id]["message"] = "İndirme iptal edildi."
                shutil.rmtree(task_dir, ignore_errors=True)
            except Exception as err:
                with lock:
                    tasks[task_id]["status"] = "error"
                    tasks[task_id]["message"] = str(err)
                shutil.rmtree(task_dir, ignore_errors=True)

        threading.Thread(target=worker, daemon=True).start()
        return jsonify({"success": True, "task_id": task_id})

    @flask_app.route("/api/cancel/<task_id>", methods=["POST"])
    def cancel_download(task_id: str):
        with lock:
            ev = cancel_events.get(task_id)
            if not ev:
                return jsonify({"success": False, "error": "Görev bulunamadı."}), 404
            ev.set()
            if task_id in tasks and tasks[task_id]["status"] in ("starting", "downloading", "processing"):
                tasks[task_id]["message"] = "İptal ediliyor..."
        return jsonify({"success": True})

    @flask_app.route("/api/progress/<task_id>")
    def get_progress(task_id: str):
        with lock:
            task = tasks.get(task_id)
            if not task:
                return jsonify({"status": "error", "message": "Görev bulunamadı."}), 404
            safe_task = {k: v for k, v in task.items() if k != "filepath"}
        return jsonify(safe_task)

    @flask_app.route("/api/file/<task_id>")
    def get_file(task_id: str):
        with lock:
            task = tasks.get(task_id)
            filepath = task.get("filepath") if task else None
        if not filepath or not os.path.exists(filepath):
            return "Dosya bulunamadı.", 404
        return send_file(filepath, as_attachment=True, download_name=os.path.basename(filepath))

    @flask_app.route("/qr")
    def qr_image():
        url = f"http://{get_local_ip()}:{request.host.split(':')[-1] if ':' in request.host else 5000}"
        qr = qrcode.QRCode(box_size=10, border=2)
        qr.add_data(url)
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        buf.seek(0)
        return send_file(buf, mimetype="image/png")

    return flask_app, tasks


class MobileServer:
    """In-process threaded Flask server lifecycle controller."""

    def __init__(self, engine: DownloadEngine, port: int = 5000):
        self.engine = engine
        self.port = port
        self.temp_dir = os.path.join(get_data_dir(), "temp_mobile_downloads")
        self._server = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    @property
    def is_running(self) -> bool:
        return self._server is not None and self._thread is not None and self._thread.is_alive()

    @property
    def url(self) -> str:
        return f"http://{get_local_ip()}:{self.port}"

    def start(self) -> str:
        with self._lock:
            if self.is_running:
                return self.url
            flask_app, _ = create_mobile_app(self.engine, self.temp_dir)
            self._server = make_server("0.0.0.0", self.port, flask_app, threaded=True)
            self._thread = threading.Thread(
                target=self._server.serve_forever,
                name="TubeFlowMobileServer",
                daemon=True,
            )
            self._thread.start()
            return self.url

    def stop(self):
        with self._lock:
            if self._server is not None:
                try:
                    self._server.shutdown()
                except Exception:
                    pass
                self._server = None
            self._thread = None


if __name__ == "__main__":
    srv = MobileServer(DownloadEngine(), port=5000)
    url = srv.start()
    print(f"TubeFlow Mobil Sunucusu aktif: {url}")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        srv.stop()
