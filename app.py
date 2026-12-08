"""
TubeFlow — Modern YouTube Video & Music Downloader (CustomTkinter Desktop App)
Features multi-item download queue, persistent history, playlist support,
and an embedded local-network mobile QR web server.
"""

import io
import os
import threading
import urllib.request
from tkinter import filedialog, messagebox

import customtkinter as ctk
import qrcode
from PIL import Image

from config import get_default_download_dir, setup_environment
from engine import AUDIO_BITRATES, DEFAULT_RESOLUTIONS, DownloadEngine
from mobile_server import MobileServer
from queue_manager import DownloadJob, DownloadQueueManager

STATUS_LABELS = {
    "queued": ("Sırada", "#6B7280"),
    "downloading": ("İndiriliyor", "#2563EB"),
    "processing": ("İşleniyor", "#D97706"),
    "completed": ("Tamamlandı", "#10893E"),
    "failed": ("Hata", "#DC2626"),
    "cancelled": ("İptal Edildi", "#71717A"),
}


class JobRowWidget(ctk.CTkFrame):
    """In-place updatable card for a single queued/active/finished download job."""

    def __init__(self, master, job: DownloadJob, callbacks: dict):
        super().__init__(master, corner_radius=10, fg_color=("gray90", "#1E1E24"))
        self.job_id = job.id
        self.callbacks = callbacks
        self._last_status = None

        top = ctk.CTkFrame(self, fg_color="transparent")
        top.pack(fill="x", padx=12, pady=(10, 4))

        self.title_lbl = ctk.CTkLabel(
            top,
            text=job.title,
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            anchor="w",
        )
        self.title_lbl.pack(side="left", fill="x", expand=True, padx=(0, 8))

        badge_text = f"{job.mode.upper()} • {job.quality}"
        self.meta_badge = ctk.CTkLabel(
            top,
            text=badge_text,
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=("gray35", "gray70"),
        )
        self.meta_badge.pack(side="left", padx=(0, 10))

        self.status_badge = ctk.CTkLabel(
            top,
            text="Sırada",
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            corner_radius=6,
            padx=8,
            pady=2,
            text_color="white",
            fg_color="#6B7280",
        )
        self.status_badge.pack(side="right")

        self.progress = ctk.CTkProgressBar(self, height=8)
        self.progress.set(0)
        self.progress.pack(fill="x", padx=12, pady=(2, 4))

        bottom = ctk.CTkFrame(self, fg_color="transparent")
        bottom.pack(fill="x", padx=12, pady=(0, 8))

        self.info_lbl = ctk.CTkLabel(
            bottom,
            text=job.message,
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=("gray40", "gray70"),
            anchor="w",
        )
        self.info_lbl.pack(side="left", fill="x", expand=True)

        self.actions_frame = ctk.CTkFrame(bottom, fg_color="transparent")
        self.actions_frame.pack(side="right")

        self.update_from_job(job)

    def update_from_job(self, job: DownloadJob):
        display_title = job.title if len(job.title) <= 68 else job.title[:65] + "..."
        self.title_lbl.configure(text=display_title)

        label_text, color = STATUS_LABELS.get(job.status, (job.status, "#6B7280"))
        self.status_badge.configure(text=label_text, fg_color=color)
        self.progress.set(max(0.0, min(1.0, job.percent / 100.0)))

        if job.status == "downloading":
            parts = [f"%{job.percent:.1f}"]
            if job.size:
                parts.append(job.size)
            if job.speed:
                parts.append(job.speed)
            if job.eta:
                parts.append(f"Kalan: {job.eta}")
            self.info_lbl.configure(text="  •  ".join(parts))
        else:
            msg = job.message if len(job.message) <= 95 else job.message[:92] + "..."
            self.info_lbl.configure(text=msg)

        if job.status != self._last_status:
            self._last_status = job.status
            self._rebuild_actions(job)

    def _rebuild_actions(self, job: DownloadJob):
        for child in self.actions_frame.winfo_children():
            child.destroy()

        if job.status in ("queued", "downloading", "processing"):
            ctk.CTkButton(
                self.actions_frame,
                text="İptal",
                width=64,
                height=26,
                fg_color="#A22824",
                hover_color="#7E1F1C",
                font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
                command=lambda: self.callbacks["cancel"](job.id),
            ).pack(side="right")
        elif job.status in ("failed", "cancelled"):
            ctk.CTkButton(
                self.actions_frame,
                text="Sil",
                width=48,
                height=26,
                fg_color=("gray75", "gray30"),
                hover_color=("gray65", "gray40"),
                font=ctk.CTkFont(family="Segoe UI", size=11),
                command=lambda: self.callbacks["remove"](job.id),
            ).pack(side="right", padx=(6, 0))
            ctk.CTkButton(
                self.actions_frame,
                text="Tekrar Dene",
                width=88,
                height=26,
                fg_color="#1f538d",
                hover_color="#14375e",
                font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
                command=lambda: self.callbacks["retry"](job.id),
            ).pack(side="right")
        elif job.status == "completed":
            ctk.CTkButton(
                self.actions_frame,
                text="Sil",
                width=48,
                height=26,
                fg_color=("gray75", "gray30"),
                hover_color=("gray65", "gray40"),
                font=ctk.CTkFont(family="Segoe UI", size=11),
                command=lambda: self.callbacks["remove"](job.id),
            ).pack(side="right", padx=(6, 0))
            ctk.CTkButton(
                self.actions_frame,
                text="Klasörü Aç",
                width=82,
                height=26,
                fg_color="#10893E",
                hover_color="#0D6B30",
                font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
                command=lambda: self.callbacks["open_dir"](job.download_dir),
            ).pack(side="right")


class TubeFlowApp(ctk.CTk):
    def __init__(self):
        super().__init__()

        self.env = setup_environment()
        self.engine = DownloadEngine()
        self.queue_manager = DownloadQueueManager(self.engine)
        self.mobile_server = MobileServer(self.engine, port=5000)

        self.download_dir = get_default_download_dir()
        self.current_video_info: dict | None = None
        self._job_widgets: dict[str, JobRowWidget] = {}
        self._ui_refresh_pending = False
        self._last_history_signature: tuple = ()

        self.title("TubeFlow — YouTube Video & Müzik İndirici")
        self.geometry("920x820")
        self.minsize(820, 700)

        ctk.set_appearance_mode("Dark")
        ctk.set_default_color_theme("blue")
        self.protocol("WM_DELETE_WINDOW", self.on_close)

        self._build_ui()
        self.queue_manager.set_on_change(self._schedule_refresh)
        self._refresh_all()

    # ========================== UI Construction ==========================

    def _build_ui(self):
        # Header Bar
        header = ctk.CTkFrame(self, corner_radius=0, height=62)
        header.pack(fill="x", padx=0, pady=0)

        title_lbl = ctk.CTkLabel(
            header,
            text="▶ TubeFlow",
            font=ctk.CTkFont(family="Segoe UI", size=22, weight="bold"),
            text_color=("#E50914", "#FF3333"),
        )
        title_lbl.pack(side="left", padx=(20, 8), pady=14)

        sub_lbl = ctk.CTkLabel(
            header,
            text="MP4 • MP3 • Kuyruk • Mobil QR",
            font=ctk.CTkFont(family="Segoe UI", size=12),
            text_color=("gray45", "gray70"),
        )
        sub_lbl.pack(side="left", pady=14)

        self.theme_switch = ctk.CTkSwitch(
            header,
            text="Karanlık Mod",
            command=self._toggle_theme,
            font=ctk.CTkFont(family="Segoe UI", size=12),
        )
        self.theme_switch.select()
        self.theme_switch.pack(side="right", padx=20, pady=14)

        self.mobile_btn = ctk.CTkButton(
            header,
            text="📱 Mobil Web (QR)",
            width=145,
            height=32,
            fg_color="#10893E",
            hover_color="#0D6B30",
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=self._show_mobile_dialog,
        )
        self.mobile_btn.pack(side="right", padx=(0, 12), pady=14)

        # Tabs
        self.tabs = ctk.CTkTabview(self, corner_radius=12)
        self.tabs.pack(fill="both", expand=True, padx=16, pady=(10, 14))

        self.tab_main = self.tabs.add("İndir & Kuyruk")
        self.tab_history = self.tabs.add("Geçmiş")

        self._build_main_tab()
        self._build_history_tab()

    def _build_main_tab(self):
        # URL Card
        url_card = ctk.CTkFrame(self.tab_main, corner_radius=10)
        url_card.pack(fill="x", padx=6, pady=(6, 10))

        input_row = ctk.CTkFrame(url_card, fg_color="transparent")
        input_row.pack(fill="x", padx=14, pady=12)

        self.url_entry = ctk.CTkEntry(
            input_row,
            placeholder_text="https://www.youtube.com/watch?v=... veya Playlist bağlantısı yapıştırın",
            font=ctk.CTkFont(family="Segoe UI", size=13),
            height=38,
        )
        self.url_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.url_entry.bind("<Return>", lambda _e: self._start_fetch_info())

        ctk.CTkButton(
            input_row,
            text="📋 Yapıştır",
            width=88,
            height=38,
            command=self._paste_clipboard,
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
        ).pack(side="left", padx=(0, 8))

        self.fetch_btn = ctk.CTkButton(
            input_row,
            text="🔍 Bilgi Getir",
            width=115,
            height=38,
            fg_color="#1f538d",
            hover_color="#14375e",
            command=self._start_fetch_info,
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
        )
        self.fetch_btn.pack(side="left")

        # Preview + Options side-by-side card
        top_card = ctk.CTkFrame(self.tab_main, corner_radius=10)
        top_card.pack(fill="x", padx=6, pady=(0, 10))

        preview_row = ctk.CTkFrame(top_card, fg_color="transparent")
        preview_row.pack(fill="x", padx=14, pady=(12, 10))

        self.thumb_label = ctk.CTkLabel(
            preview_row,
            text="Önizleme Yok",
            width=168,
            height=96,
            fg_color=("gray82", "gray20"),
            corner_radius=8,
            font=ctk.CTkFont(family="Segoe UI", size=11),
        )
        self.thumb_label.pack(side="left", padx=(0, 14))

        details_col = ctk.CTkFrame(preview_row, fg_color="transparent")
        details_col.pack(side="left", fill="both", expand=True)

        self.title_label = ctk.CTkLabel(
            details_col,
            text="Bağlantı yapıştırıp 'Bilgi Getir'e tıklayın veya doğrudan kuyruğa ekleyin.",
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            anchor="w",
            justify="left",
            wraplength=560,
        )
        self.title_label.pack(fill="x", pady=(0, 3))

        self.channel_label = ctk.CTkLabel(
            details_col,
            text="Kanal: --",
            font=ctk.CTkFont(family="Segoe UI", size=12),
            text_color=("gray40", "gray70"),
            anchor="w",
        )
        self.channel_label.pack(fill="x")

        self.meta_label = ctk.CTkLabel(
            details_col,
            text="Süre: --  |  İzlenme: --",
            font=ctk.CTkFont(family="Segoe UI", size=12),
            text_color=("gray40", "gray70"),
            anchor="w",
        )
        self.meta_label.pack(fill="x", pady=(0, 4))

        self.playlist_var = ctk.BooleanVar(value=True)
        self.playlist_checkbox = ctk.CTkCheckBox(
            details_col,
            text="Tüm Çalma Listesini İndir",
            variable=self.playlist_var,
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
        )

        # Controls Row (Format, Quality, Folder, Add Button)
        controls_row = ctk.CTkFrame(top_card, fg_color="transparent")
        controls_row.pack(fill="x", padx=14, pady=(0, 10))

        self.format_seg = ctk.CTkSegmentedButton(
            controls_row,
            values=["🎬 MP4", "🎵 MP3"],
            command=self._on_format_changed,
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
        )
        self.format_seg.set("🎬 MP4")
        self.format_seg.pack(side="left", padx=(0, 10))

        self.quality_menu = ctk.CTkOptionMenu(
            controls_row,
            values=list(DEFAULT_RESOLUTIONS),
            width=195,
            height=34,
            font=ctk.CTkFont(family="Segoe UI", size=12),
        )
        self.quality_menu.set(DEFAULT_RESOLUTIONS[0])
        self.quality_menu.pack(side="left", padx=(0, 10))

        self.add_queue_btn = ctk.CTkButton(
            controls_row,
            text="🚀 Kuyruğa Ekle ve İndir",
            height=36,
            fg_color="#10893E",
            hover_color="#0D6B30",
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            command=self._enqueue_download,
        )
        self.add_queue_btn.pack(side="right", fill="x", expand=True)

        # Folder Row
        dest_row = ctk.CTkFrame(top_card, fg_color="transparent")
        dest_row.pack(fill="x", padx=14, pady=(0, 12))

        ctk.CTkLabel(
            dest_row,
            text="Klasör:",
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
        ).pack(side="left", padx=(0, 8))

        self.dest_entry = ctk.CTkEntry(dest_row, font=ctk.CTkFont(family="Segoe UI", size=12), height=32)
        self.dest_entry.insert(0, self.download_dir)
        self.dest_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))

        ctk.CTkButton(
            dest_row,
            text="📂 Gözat",
            width=80,
            height=32,
            command=self._browse_folder,
            font=ctk.CTkFont(family="Segoe UI", size=12),
        ).pack(side="left", padx=(0, 6))

        ctk.CTkButton(
            dest_row,
            text="📁 Aç",
            width=64,
            height=32,
            fg_color=("gray75", "gray30"),
            hover_color=("gray65", "gray40"),
            command=lambda: self._open_path(self.dest_entry.get().strip()),
            font=ctk.CTkFont(family="Segoe UI", size=12),
        ).pack(side="left")

        # Queue Section
        queue_card = ctk.CTkFrame(self.tab_main, corner_radius=10)
        queue_card.pack(fill="both", expand=True, padx=6, pady=(0, 6))

        q_header = ctk.CTkFrame(queue_card, fg_color="transparent")
        q_header.pack(fill="x", padx=14, pady=(10, 4))

        self.queue_title_lbl = ctk.CTkLabel(
            q_header,
            text="İndirme Kuyruğu (0)",
            font=ctk.CTkFont(family="Segoe UI", size=14, weight="bold"),
        )
        self.queue_title_lbl.pack(side="left")

        ctk.CTkButton(
            q_header,
            text="Bitenleri Temizle",
            width=125,
            height=28,
            fg_color=("gray75", "gray28"),
            hover_color=("gray65", "gray38"),
            font=ctk.CTkFont(family="Segoe UI", size=11),
            command=self.queue_manager.clear_finished_jobs,
        ).pack(side="right")

        self.queue_scroll = ctk.CTkScrollableFrame(queue_card, fg_color="transparent")
        self.queue_scroll.pack(fill="both", expand=True, padx=8, pady=(0, 8))

        self.queue_empty_lbl = ctk.CTkLabel(
            self.queue_scroll,
            text="Kuyruk boş. Yukarıdan video ekleyerek birden fazla indirmeyi sıraya alabilirsiniz.",
            font=ctk.CTkFont(family="Segoe UI", size=12),
            text_color=("gray45", "gray60"),
        )
        self.queue_empty_lbl.pack(pady=36)

    def _build_history_tab(self):
        h_header = ctk.CTkFrame(self.tab_history, fg_color="transparent")
        h_header.pack(fill="x", padx=10, pady=(6, 6))

        self.history_title_lbl = ctk.CTkLabel(
            h_header,
            text="Tamamlanan İndirmeler (0)",
            font=ctk.CTkFont(family="Segoe UI", size=14, weight="bold"),
        )
        self.history_title_lbl.pack(side="left")

        ctk.CTkButton(
            h_header,
            text="Geçmişi Temizle",
            width=125,
            height=30,
            fg_color="#A22824",
            hover_color="#7E1F1C",
            font=ctk.CTkFont(family="Segoe UI", size=12),
            command=self._confirm_clear_history,
        ).pack(side="right")

        self.history_scroll = ctk.CTkScrollableFrame(self.tab_history, fg_color="transparent")
        self.history_scroll.pack(fill="both", expand=True, padx=6, pady=(0, 6))

    # ========================== Events & Actions ==========================

    def _toggle_theme(self):
        if self.theme_switch.get() == 1:
            ctk.set_appearance_mode("Dark")
            self.theme_switch.configure(text="Karanlık Mod")
        else:
            ctk.set_appearance_mode("Light")
            self.theme_switch.configure(text="Aydınlık Mod")

    def _paste_clipboard(self):
        try:
            text = self.clipboard_get().strip()
        except Exception:
            return
        if text:
            self.url_entry.delete(0, "end")
            self.url_entry.insert(0, text)
            self._start_fetch_info()

    def _browse_folder(self):
        folder = filedialog.askdirectory(initialdir=self.dest_entry.get().strip() or self.download_dir)
        if folder:
            self.dest_entry.delete(0, "end")
            self.dest_entry.insert(0, folder)
            self.download_dir = folder

    def _open_path(self, path: str | None):
        if path and os.path.exists(path):
            os.startfile(path)
        else:
            messagebox.showwarning("Bulunamadı", "Dosya veya klasör artık mevcut değil.")

    def _on_format_changed(self, value: str):
        if "MP3" in value:
            self.quality_menu.configure(values=list(AUDIO_BITRATES))
            self.quality_menu.set(AUDIO_BITRATES[0])
        else:
            res = (
                self.current_video_info.get("available_resolutions")
                if self.current_video_info
                else DEFAULT_RESOLUTIONS
            )
            self.quality_menu.configure(values=list(res))
            self.quality_menu.set(res[0])

    # ========================== Metadata Fetching ==========================

    def _start_fetch_info(self):
        url = self.url_entry.get().strip()
        if not url:
            messagebox.showinfo("Bağlantı Gerekli", "Lütfen geçerli bir YouTube bağlantısı girin.")
            return

        self.fetch_btn.configure(state="disabled", text="Aranıyor...")
        self.title_label.configure(text="Video bilgileri alınıyor...")
        threading.Thread(target=self._fetch_worker, args=(url,), daemon=True).start()

    def _fetch_worker(self, url: str):
        try:
            info = self.engine.fetch_info(url)
            self.after(0, self._on_info_fetched, info)
        except Exception as err:
            self.after(0, self._on_info_error, str(err))

    def _on_info_fetched(self, info: dict):
        self.fetch_btn.configure(state="normal", text="🔍 Bilgi Getir")
        self.current_video_info = info

        if info.get("corrected_url"):
            self.url_entry.delete(0, "end")
            self.url_entry.insert(0, info["corrected_url"])

        self.title_label.configure(text=info.get("title", "Başlık Yok"))
        self.channel_label.configure(text=f"Kanal: {info.get('uploader', '--')}")
        self.meta_label.configure(
            text=f"Süre: {info.get('duration_str', '--')}  |  İzlenme: {info.get('views_str', '--')}"
        )

        if info.get("is_playlist"):
            count = info.get("playlist_count", 0)
            self.playlist_checkbox.configure(text=f"Tüm Çalma Listesini İndir ({count} video)")
            self.playlist_checkbox.pack(anchor="w", pady=(2, 0))
        else:
            self.playlist_checkbox.pack_forget()

        if "MP4" in self.format_seg.get():
            res = info.get("available_resolutions") or DEFAULT_RESOLUTIONS
            self.quality_menu.configure(values=list(res))
            self.quality_menu.set(res[0])

        thumb_url = info.get("thumbnail_url")
        if thumb_url:
            threading.Thread(target=self._load_thumbnail, args=(thumb_url,), daemon=True).start()

    def _load_thumbnail(self, thumb_url: str):
        try:
            req = urllib.request.Request(thumb_url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                img = Image.open(io.BytesIO(resp.read()))
                img.thumbnail((168, 96))
                ctk_img = ctk.CTkImage(light_image=img, dark_image=img, size=img.size)
                self.after(0, lambda: self.thumb_label.configure(image=ctk_img, text=""))
        except Exception:
            pass

    def _on_info_error(self, err_msg: str):
        self.fetch_btn.configure(state="normal", text="🔍 Bilgi Getir")
        self.title_label.configure(text="Video bilgisi alınamadı.")
        messagebox.showerror("Hata", err_msg)

    # ========================== Queue & History ==========================

    def _enqueue_download(self):
        url = self.url_entry.get().strip()
        if not url:
            messagebox.showinfo("Bağlantı Gerekli", "Lütfen bir YouTube bağlantısı girin.")
            return

        dest_dir = self.dest_entry.get().strip()
        try:
            os.makedirs(dest_dir, exist_ok=True)
        except OSError as err:
            messagebox.showerror("Klasör Hatası", f"Kayıt klasörü oluşturulamadı:\n{err}")
            return

        is_mp3 = "MP3" in self.format_seg.get()
        mode = "mp3" if is_mp3 else "mp4"
        selected_quality = self.quality_menu.get()
        quality = selected_quality.split()[0] + " kbps" if is_mp3 else selected_quality

        info = self.current_video_info or {}
        is_playlist = bool(info.get("is_playlist", False))
        download_whole = bool(self.playlist_var.get()) if is_playlist else False
        title = info.get("title") or url

        self.queue_manager.add_job(
            url=url,
            title=title,
            download_dir=dest_dir,
            mode=mode,
            quality=quality,
            is_playlist=is_playlist,
            download_whole_playlist=download_whole,
        )

        # Clear input for quick next addition
        self.url_entry.delete(0, "end")
        self.current_video_info = None
        self.playlist_checkbox.pack_forget()

    def _schedule_refresh(self):
        if self._ui_refresh_pending:
            return
        self._ui_refresh_pending = True
        try:
            self.after(100, self._refresh_all)
        except Exception:
            self._ui_refresh_pending = False

    def _refresh_all(self):
        self._ui_refresh_pending = False
        self._refresh_queue_ui()
        self._refresh_history_ui()

    def _refresh_queue_ui(self):
        jobs = self.queue_manager.get_jobs()
        active_count = sum(1 for j in jobs if j.status in ("queued", "downloading", "processing"))
        self.queue_title_lbl.configure(text=f"İndirme Kuyruğu ({len(jobs)} • {active_count} aktif)")

        current_ids = {j.id for j in jobs}
        for stale_id in list(self._job_widgets.keys()):
            if stale_id not in current_ids:
                self._job_widgets.pop(stale_id).destroy()

        if not jobs:
            self.queue_empty_lbl.pack(pady=36)
            return
        self.queue_empty_lbl.pack_forget()

        callbacks = {
            "cancel": self.queue_manager.cancel_job,
            "retry": self.queue_manager.retry_job,
            "remove": self.queue_manager.remove_job,
            "open_dir": self._open_path,
        }

        for job in jobs:
            widget = self._job_widgets.get(job.id)
            if widget is None:
                widget = JobRowWidget(self.queue_scroll, job, callbacks)
                widget.pack(fill="x", pady=(0, 8), padx=4)
                self._job_widgets[job.id] = widget
            else:
                widget.update_from_job(job)

    def _refresh_history_ui(self):
        history = self.queue_manager.get_history()
        sig = tuple((h.get("id"), h.get("completed_at")) for h in history)
        if sig == self._last_history_signature:
            return
        self._last_history_signature = sig

        self.history_title_lbl.configure(text=f"Tamamlanan İndirmeler ({len(history)})")
        for child in self.history_scroll.winfo_children():
            child.destroy()

        if not history:
            ctk.CTkLabel(
                self.history_scroll,
                text="Henüz tamamlanan indirme yok.",
                font=ctk.CTkFont(family="Segoe UI", size=12),
                text_color=("gray45", "gray60"),
            ).pack(pady=40)
            return

        for item in history:
            row = ctk.CTkFrame(self.history_scroll, corner_radius=10, fg_color=("gray90", "#1E1E24"))
            row.pack(fill="x", pady=(0, 8), padx=4)

            left = ctk.CTkFrame(row, fg_color="transparent")
            left.pack(side="left", fill="x", expand=True, padx=12, pady=10)

            title = item.get("title") or item.get("url") or "Video"
            if len(title) > 64:
                title = title[:61] + "..."
            ctk.CTkLabel(
                left,
                text=title,
                font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
                anchor="w",
            ).pack(fill="x")

            meta = f"{(item.get('mode') or 'mp4').upper()} • {item.get('quality', '')}  •  {item.get('completed_at') or item.get('created_at', '')}"
            ctk.CTkLabel(
                left,
                text=meta,
                font=ctk.CTkFont(family="Segoe UI", size=11),
                text_color=("gray40", "gray70"),
                anchor="w",
            ).pack(fill="x")

            btns = ctk.CTkFrame(row, fg_color="transparent")
            btns.pack(side="right", padx=12, pady=10)

            fp = item.get("filepath")
            ddir = item.get("download_dir")
            item_id = item.get("id", "")

            if fp and os.path.exists(fp):
                ctk.CTkButton(
                    btns,
                    text="Aç",
                    width=54,
                    height=28,
                    fg_color="#10893E",
                    hover_color="#0D6B30",
                    font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
                    command=lambda p=fp: self._open_path(p),
                ).pack(side="left", padx=(0, 6))

            ctk.CTkButton(
                btns,
                text="Klasör",
                width=62,
                height=28,
                fg_color=("gray75", "gray30"),
                hover_color=("gray65", "gray40"),
                font=ctk.CTkFont(family="Segoe UI", size=11),
                command=lambda p=ddir: self._open_path(p),
            ).pack(side="left", padx=(0, 6))

            ctk.CTkButton(
                btns,
                text="Tekrar İndir",
                width=86,
                height=28,
                fg_color="#1f538d",
                hover_color="#14375e",
                font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
                command=lambda rec=item: self._redownload_from_history(rec),
            ).pack(side="left", padx=(0, 6))

            ctk.CTkButton(
                btns,
                text="✕",
                width=30,
                height=28,
                fg_color="transparent",
                hover_color=("gray80", "gray28"),
                font=ctk.CTkFont(family="Segoe UI", size=12),
                command=lambda iid=item_id: self.queue_manager.remove_history_item(iid),
            ).pack(side="left")

    def _redownload_from_history(self, item: dict):
        self.queue_manager.add_job(
            url=item.get("url", ""),
            title=item.get("title", ""),
            download_dir=item.get("download_dir") or self.download_dir,
            mode=item.get("mode", "mp4"),
            quality=item.get("quality", "En Yüksek Kalite"),
            is_playlist=bool(item.get("is_playlist", False)),
            download_whole_playlist=bool(item.get("download_whole_playlist", False)),
        )
        self.tabs.set("İndir & Kuyruk")

    def _confirm_clear_history(self):
        if not self.queue_manager.get_history():
            return
        if messagebox.askyesno("Geçmişi Temizle", "Tüm indirme geçmişi silinsin mi? (İndirilen dosyalar silinmez.)"):
            self.queue_manager.clear_history()

    # ========================== Mobile QR Dialog ==========================

    def _show_mobile_dialog(self):
        try:
            mobile_url = self.mobile_server.start()
        except OSError as err:
            messagebox.showerror("Sunucu Hatası", f"Mobil sunucu başlatılamadı (Port 5000 kullanımda olabilir):\n{err}")
            return

        dialog = ctk.CTkToplevel(self)
        dialog.title("📱 TubeFlow Mobil Web & QR Kod")
        dialog.geometry("440x520")
        dialog.resizable(False, False)
        dialog.grab_set()

        ctk.CTkLabel(
            dialog,
            text="📱 Telefondan İndir",
            font=ctk.CTkFont(family="Segoe UI", size=19, weight="bold"),
            text_color="#10893E",
        ).pack(pady=(20, 4))

        ctk.CTkLabel(
            dialog,
            text="Aynı Wi-Fi ağındaki telefonunuzdan QR kodu okutun\nveya aşağıdaki adresi tarayıcıda açın.",
            font=ctk.CTkFont(family="Segoe UI", size=12),
            text_color=("gray35", "gray70"),
        ).pack(pady=(0, 12), padx=20)

        qr = qrcode.QRCode(box_size=6, border=2)
        qr.add_data(mobile_url)
        qr.make(fit=True)
        pil_img = qr.make_image(fill_color="black", back_color="white").convert("RGB")
        ctk_img = ctk.CTkImage(light_image=pil_img, dark_image=pil_img, size=(220, 220))

        qr_lbl = ctk.CTkLabel(dialog, image=ctk_img, text="")
        qr_lbl.pack(pady=8)

        url_box = ctk.CTkFrame(dialog, fg_color=("gray85", "gray20"), corner_radius=8)
        url_box.pack(fill="x", padx=28, pady=12)

        ctk.CTkLabel(
            url_box,
            text=mobile_url,
            font=ctk.CTkFont(family="Consolas", size=14, weight="bold"),
            text_color=("#1f538d", "#38BDF8"),
        ).pack(side="left", padx=14, pady=8)

        def copy_url():
            dialog.clipboard_clear()
            dialog.clipboard_append(mobile_url)
            messagebox.showinfo("Kopyalandı", "Adres panoya kopyalandı!", parent=dialog)

        ctk.CTkButton(url_box, text="Kopyala", width=74, height=28, command=copy_url).pack(side="right", padx=10, pady=8)

        ctk.CTkLabel(
            dialog,
            text="Sunucu uygulama açıkken arka planda çalışır, kapanınca otomatik durur.",
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=("gray45", "gray60"),
        ).pack(pady=(4, 10))

        ctk.CTkButton(
            dialog,
            text="Sunucuyu Durdur ve Kapat",
            width=190,
            height=34,
            fg_color="#A22824",
            hover_color="#7E1F1C",
            command=lambda: (self.mobile_server.stop(), dialog.destroy()),
        ).pack(pady=(0, 14))

    # ========================== Shutdown ==========================

    def on_close(self):
        if self.queue_manager.has_active_jobs():
            if not messagebox.askyesno("Çıkış", "Devam eden indirmeler var. Uygulamayı kapatmak istiyor musunuz?"):
                return
        self.queue_manager.shutdown()
        self.mobile_server.stop()
        self.destroy()


def main():
    app = TubeFlowApp()
    app.mainloop()


if __name__ == "__main__":
    main()
