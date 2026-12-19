#!/usr/bin/env python3
"""Custom Spotify-themed Tkinter GUI for Spotify-Tools."""

import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from core import (  # noqa: E402
    NUM_THREADS,
    dedupe_accounts_by_sp_dc,
    find_cookie_files,
    parse_accounts_from_file,
)
from check import check_single_account, save_account_check  # noqa: E402
from link_gen import generate_link_for_manager  # noqa: E402
from upgrade import (  # noqa: E402
    _save_upgraded_manager,
    check_single_upgrade_account,
    implant_single_upgrade,
    resolve_individuals_file,
)

# Palette
BG_DARK = "#121212"
BG_CARD = "#181818"
BG_INPUT = "#222222"
BORDER = "#2A2A2A"
SPOTIFY_GREEN = "#1DB954"
SPOTIFY_GREEN_HOVER = "#1ED760"
TEXT_PRIMARY = "#FFFFFF"
TEXT_MUTED = "#B3B3B3"
ACCENT_BLUE = "#3B82F6"
ACCENT_PURPLE = "#A855F7"
ACCENT_YELLOW = "#FACC15"
ACCENT_RED = "#EF4444"


def _find_rar_extractor() -> tuple[str, str] | None:
    """Finds an installed RAR/7z CLI extractor on Windows or Linux."""
    candidates = [
        ("unrar", shutil.which("unrar")),
        ("7z", shutil.which("7z")),
        ("unrar", r"C:\Program Files\WinRAR\UnRAR.exe"),
        ("unrar", r"C:\Program Files (x86)\WinRAR\UnRAR.exe"),
        ("7z", r"C:\Program Files\7-Zip\7z.exe"),
        ("7z", r"C:\Program Files (x86)\7-Zip\7z.exe"),
    ]
    for kind, path in candidates:
        if path and os.path.isfile(path):
            return kind, path
    return None


def _extract_archive(archive_path: str, dest_dir: str) -> None:
    """Extracts a .zip or .rar archive into dest_dir."""
    ext = os.path.splitext(archive_path)[1].lower()
    if ext == ".zip":
        with zipfile.ZipFile(archive_path, "r") as zf:
            zf.extractall(dest_dir)
        return

    if ext == ".rar":
        extractor = _find_rar_extractor()
        if not extractor:
            raise RuntimeError(
                "To extract .rar files, install WinRAR or 7-Zip (or convert the archive to .zip)."
            )
        kind, exe = extractor
        if kind == "unrar":
            cmd = [exe, "x", "-o+", "-y", archive_path, dest_dir]
        else:
            cmd = [exe, "x", f"-o{dest_dir}", "-y", archive_path]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            creationflags=creationflags,
        )
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or proc.stdout.strip() or "Failed to extract .rar archive.")
        return

    raise RuntimeError(f"Unsupported archive format: {ext}")


class SpotifyToolsApp:
    """Main Tkinter desktop application for Spotify-Tools."""

    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("Spotify Multi-Tool Suite")
        self.root.geometry("920x660")
        self.root.minsize(820, 580)
        self.root.configure(bg=BG_DARK)

        self.ui_queue: queue.Queue = queue.Queue()
        self.is_running = False
        self.stop_event = threading.Event()
        self.selected_source_path = ""
        self.selected_source_type = ""  # "folder" or "archive"
        self.selected_output_dir = ""
        self.extracted_temp_dir: str | None = None
        self.dry_run_var = tk.BooleanVar(value=False)

        self.stat_vars = {
            "TOTAL": tk.StringVar(value="0"),
            "MANAGER": tk.StringVar(value="0"),
            "INVITED": tk.StringVar(value="0"),
            "INDIVIDUAL": tk.StringVar(value="0"),
            "STUDENT": tk.StringVar(value="0"),
            "FREE": tk.StringVar(value="0"),
            "EXPIRED": tk.StringVar(value="0"),
        }
        self.source_label_var = tk.StringVar(value="No cookies folder or archive selected")
        self.output_label_var = tk.StringVar(value="No output folder selected (creates 'results/' inside)")
        self.status_var = tk.StringVar(value="Ready — 1) Select input cookies, 2) Select output folder, then run.")

        self._configure_styles()
        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self._on_exit)
        self.root.after(80, self._poll_queue)

    def _configure_styles(self):
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure(
            "Spotify.Horizontal.TProgressbar",
            troughcolor=BG_INPUT,
            background=SPOTIFY_GREEN,
            bordercolor=BG_INPUT,
            lightcolor=SPOTIFY_GREEN,
            darkcolor=SPOTIFY_GREEN,
            thickness=10,
        )

    def _build_ui(self):
        # Header
        header = tk.Frame(self.root, bg=BG_DARK, padx=20, pady=14)
        header.pack(fill="x")

        title_lbl = tk.Label(
            header,
            text="SPOTIFY MULTI-TOOL",
            font=("Segoe UI", 18, "bold"),
            fg=SPOTIFY_GREEN_HOVER,
            bg=BG_DARK,
        )
        title_lbl.pack(side="left")

        subtitle_lbl = tk.Label(
            header,
            text="  /check  •  /upgrade  •  /link-gen",
            font=("Segoe UI", 10),
            fg=TEXT_MUTED,
            bg=BG_DARK,
        )
        subtitle_lbl.pack(side="left", pady=(6, 0))

        exit_btn = tk.Button(
            header,
            text="Exit",
            command=self._on_exit,
            bg=BG_INPUT,
            fg=TEXT_PRIMARY,
            activebackground="#333333",
            activeforeground=TEXT_PRIMARY,
            relief="flat",
            padx=14,
            pady=5,
            cursor="hand2",
            font=("Segoe UI", 9, "bold"),
        )
        exit_btn.pack(side="right")

        # Source Picker Card
        src_card = tk.Frame(self.root, bg=BG_CARD, highlightbackground=BORDER, highlightthickness=1, padx=16, pady=12)
        src_card.pack(fill="x", padx=20, pady=(0, 10))

        src_top = tk.Frame(src_card, bg=BG_CARD)
        src_top.pack(fill="x")

        tk.Label(
            src_top,
            text="1. Select Cookies Source (Folder / .zip / .rar)",
            font=("Segoe UI", 10, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_CARD,
        ).pack(side="left")

        btn_frame = tk.Frame(src_top, bg=BG_CARD)
        btn_frame.pack(side="right")

        self._make_button(btn_frame, "Select Folder", self._select_folder, bg="#2A2A2A").pack(side="left", padx=(0, 8))
        self._make_button(btn_frame, "Select ZIP / RAR", self._select_archive, bg="#2A2A2A").pack(side="left")

        src_path_box = tk.Label(
            src_card,
            textvariable=self.source_label_var,
            font=("Consolas", 9),
            fg=SPOTIFY_GREEN_HOVER,
            bg=BG_INPUT,
            anchor="w",
            padx=10,
            pady=7,
        )
        src_path_box.pack(fill="x", pady=(8, 0))

        # Output Folder Picker Card
        out_card = tk.Frame(self.root, bg=BG_CARD, highlightbackground=BORDER, highlightthickness=1, padx=16, pady=12)
        out_card.pack(fill="x", padx=20, pady=(0, 10))

        out_top = tk.Frame(out_card, bg=BG_CARD)
        out_top.pack(fill="x")

        tk.Label(
            out_top,
            text="2. Select Output Folder (creates 'results/' inside)",
            font=("Segoe UI", 10, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_CARD,
        ).pack(side="left")

        self._make_button(out_top, "Select Output Folder", self._select_output_folder, bg="#2A2A2A").pack(side="right")

        out_path_box = tk.Label(
            out_card,
            textvariable=self.output_label_var,
            font=("Consolas", 9),
            fg=ACCENT_BLUE,
            bg=BG_INPUT,
            anchor="w",
            padx=10,
            pady=7,
        )
        out_path_box.pack(fill="x", pady=(8, 0))

        # Action Bar
        action_card = tk.Frame(self.root, bg=BG_CARD, highlightbackground=BORDER, highlightthickness=1, padx=16, pady=12)
        action_card.pack(fill="x", padx=20, pady=(0, 10))

        tk.Label(
            action_card,
            text="3. Run Action",
            font=("Segoe UI", 10, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_CARD,
        ).pack(anchor="w", pady=(0, 8))

        controls = tk.Frame(action_card, bg=BG_CARD)
        controls.pack(fill="x")

        self.btn_check = self._make_button(
            controls, "▶  Check Cookies (/check)", self._start_check, bg=SPOTIFY_GREEN, fg="#000000", bold=True
        )
        self.btn_check.pack(side="left", padx=(0, 8))

        self.btn_upgrade = self._make_button(
            controls, "⚡  Upgrade Family (/upgrade)", self._start_upgrade, bg=ACCENT_PURPLE, fg=TEXT_PRIMARY, bold=True
        )
        self.btn_upgrade.pack(side="left", padx=(0, 8))

        self.btn_links = self._make_button(
            controls, "🔗  Generate Links (/link-gen)", self._start_link_gen, bg=ACCENT_BLUE, fg=TEXT_PRIMARY, bold=True
        )
        self.btn_links.pack(side="left", padx=(0, 12))

        dry_chk = tk.Checkbutton(
            controls,
            text="Dry Run (Upgrade)",
            variable=self.dry_run_var,
            bg=BG_CARD,
            fg=TEXT_MUTED,
            selectcolor=BG_INPUT,
            activebackground=BG_CARD,
            activeforeground=TEXT_PRIMARY,
            font=("Segoe UI", 9),
        )
        dry_chk.pack(side="left")

        self.btn_open_results = self._make_button(controls, "Open Results", self._open_results_dir, bg="#2A2A2A")
        self.btn_open_results.pack(side="right")

        self.btn_stop = self._make_button(controls, "Stop", self._stop_current, bg=ACCENT_RED, fg=TEXT_PRIMARY)
        self.btn_stop.pack(side="right", padx=(0, 8))
        self.btn_stop.configure(state="disabled")

        # Stats Row
        stats_frame = tk.Frame(self.root, bg=BG_DARK)
        stats_frame.pack(fill="x", padx=20, pady=(0, 10))

        stat_defs = [
            ("TOTAL", "Total", TEXT_PRIMARY),
            ("MANAGER", "Manager", SPOTIFY_GREEN_HOVER),
            ("INVITED", "Invited", ACCENT_BLUE),
            ("INDIVIDUAL", "Individual", ACCENT_PURPLE),
            ("STUDENT", "Student", ACCENT_YELLOW),
            ("FREE", "Free", TEXT_MUTED),
            ("EXPIRED", "Expired", ACCENT_RED),
        ]
        for idx, (key, title, color) in enumerate(stat_defs):
            box = tk.Frame(stats_frame, bg=BG_CARD, highlightbackground=BORDER, highlightthickness=1, padx=8, pady=8)
            box.grid(row=0, column=idx, sticky="nsew", padx=(0 if idx == 0 else 6, 0))
            stats_frame.columnconfigure(idx, weight=1)
            tk.Label(box, text=title, font=("Segoe UI", 8), fg=TEXT_MUTED, bg=BG_CARD).pack()
            tk.Label(box, textvariable=self.stat_vars[key], font=("Segoe UI", 14, "bold"), fg=color, bg=BG_CARD).pack()

        # Progress & Status
        prog_frame = tk.Frame(self.root, bg=BG_DARK, padx=20)
        prog_frame.pack(fill="x", pady=(0, 8))

        self.progress = ttk.Progressbar(
            prog_frame, style="Spotify.Horizontal.TProgressbar", mode="determinate", maximum=100
        )
        self.progress.pack(fill="x")

        tk.Label(
            prog_frame,
            textvariable=self.status_var,
            font=("Segoe UI", 9),
            fg=TEXT_MUTED,
            bg=BG_DARK,
            anchor="w",
        ).pack(fill="x", pady=(4, 0))

        # Log Output
        log_card = tk.Frame(self.root, bg=BG_CARD, highlightbackground=BORDER, highlightthickness=1, padx=10, pady=10)
        log_card.pack(fill="both", expand=True, padx=20, pady=(0, 16))

        log_hdr = tk.Frame(log_card, bg=BG_CARD)
        log_hdr.pack(fill="x", pady=(0, 6))
        tk.Label(log_hdr, text="Activity Log", font=("Segoe UI", 9, "bold"), fg=TEXT_MUTED, bg=BG_CARD).pack(side="left")
        self._make_button(log_hdr, "Clear Log", self._clear_log, bg="#2A2A2A").pack(side="right")

        self.log_text = scrolledtext.ScrolledText(
            log_card,
            bg="#0D0D0D",
            fg=TEXT_PRIMARY,
            insertbackground=TEXT_PRIMARY,
            font=("Consolas", 9),
            relief="flat",
            state="disabled",
            wrap="word",
        )
        self.log_text.pack(fill="both", expand=True)
        self.log_text.tag_config("green", foreground=SPOTIFY_GREEN_HOVER)
        self.log_text.tag_config("red", foreground=ACCENT_RED)
        self.log_text.tag_config("yellow", foreground=ACCENT_YELLOW)
        self.log_text.tag_config("blue", foreground=ACCENT_BLUE)
        self.log_text.tag_config("purple", foreground=ACCENT_PURPLE)
        self.log_text.tag_config("muted", foreground=TEXT_MUTED)

    def _make_button(self, parent, text, command, bg="#2A2A2A", fg=TEXT_PRIMARY, bold=False):
        font = ("Segoe UI", 9, "bold" if bold else "normal")
        return tk.Button(
            parent,
            text=text,
            command=command,
            bg=bg,
            fg=fg,
            activebackground=SPOTIFY_GREEN_HOVER if bg == SPOTIFY_GREEN else "#383838",
            activeforeground=fg,
            relief="flat",
            padx=12,
            pady=6,
            cursor="hand2",
            font=font,
        )

    def _clear_temp_extract(self):
        if self.extracted_temp_dir and os.path.isdir(self.extracted_temp_dir):
            shutil.rmtree(self.extracted_temp_dir, ignore_errors=True)
        self.extracted_temp_dir = None

    def _select_folder(self):
        if self.is_running:
            return
        folder = filedialog.askdirectory(title="Select Cookies Folder")
        if not folder:
            return
        self._clear_temp_extract()
        self.selected_source_path = folder
        self.selected_source_type = "folder"
        self.source_label_var.set(f"[FOLDER] {folder}")
        self._log(f"Selected cookies folder: {folder}", "green")
        self.status_var.set("Folder selected. Click 'Check Cookies (/check)' to start.")

    def _select_archive(self):
        if self.is_running:
            return
        archive = filedialog.askopenfilename(
            title="Select Cookies Archive (.zip or .rar)",
            filetypes=[("Archive files", "*.zip *.rar"), ("ZIP archives", "*.zip"), ("RAR archives", "*.rar")],
        )
        if not archive:
            return
        self._clear_temp_extract()
        self.selected_source_path = archive
        self.selected_source_type = "archive"
        self.source_label_var.set(f"[ARCHIVE] {archive}")
        self._log(f"Selected archive: {archive}", "green")
        self.status_var.set("Archive selected. Now select an output folder if not set.")

    def _select_output_folder(self):
        if self.is_running:
            return
        folder = filedialog.askdirectory(title="Select Output Folder (where 'results/' will be saved)")
        if not folder:
            return
        self.selected_output_dir = folder
        results_path = os.path.join(folder, "results")
        self.output_label_var.set(f"[OUTPUT] {results_path}")
        self._log(f"Selected output folder: {results_path}", "blue")
        self.status_var.set("Output folder selected. Ready to run!")

    def _get_results_dir(self) -> str | None:
        if not self.selected_output_dir:
            messagebox.showwarning("No Output Folder", "Please select an output folder first (Step 2).")
            return None
        results_dir = os.path.join(self.selected_output_dir, "results")
        os.makedirs(results_dir, exist_ok=True)
        return results_dir

    def _prepare_cookie_root(self) -> str | None:
        if not self.selected_source_path:
            messagebox.showwarning("No Cookies Selected", "Please select a cookies folder, .zip, or .rar file first.")
            return None
        if self.selected_source_type == "folder":
            if not os.path.isdir(self.selected_source_path):
                messagebox.showerror("Folder Missing", "The selected cookies folder no longer exists.")
                return None
            return self.selected_source_path
        if self.selected_source_type == "archive":
            self._clear_temp_extract()
            tmp = tempfile.mkdtemp(prefix="spotify_cookies_")
            self.extracted_temp_dir = tmp
            self._emit("log", f"Extracting {os.path.basename(self.selected_source_path)}...", "muted")
            _extract_archive(self.selected_source_path, tmp)
            return tmp
        return None

    def _set_running(self, running: bool, status_msg: str = ""):
        self.is_running = running
        state = "disabled" if running else "normal"
        self.btn_check.configure(state=state)
        self.btn_upgrade.configure(state=state)
        self.btn_links.configure(state=state)
        self.btn_stop.configure(state="normal" if running else "disabled")
        if status_msg:
            self.status_var.set(status_msg)

    def _stop_current(self):
        self.stop_event.set()
        self._log("Stopping after in-flight requests finish...", "yellow")

    def _clear_log(self):
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def _open_results_dir(self):
        results_dir = self._get_results_dir()
        if not results_dir:
            return
        try:
            if os.name == "nt":
                os.startfile(results_dir)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", results_dir])
            else:
                subprocess.Popen(["xdg-open", results_dir])
        except Exception as e:
            messagebox.showerror("Open Results", str(e))

    def _emit(self, kind: str, *args):
        self.ui_queue.put((kind, args))

    def _log(self, msg: str, tag: str = ""):
        self.log_text.configure(state="normal")
        if tag:
            self.log_text.insert("end", msg + "\n", tag)
        else:
            self.log_text.insert("end", msg + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _poll_queue(self):
        try:
            while True:
                kind, args = self.ui_queue.get_nowait()
                if kind == "log":
                    self._log(args[0], args[1] if len(args) > 1 else "")
                elif kind == "stat":
                    key, val = args
                    if key in self.stat_vars:
                        self.stat_vars[key].set(str(val))
                elif kind == "progress":
                    done, total = args
                    pct = int((done / total) * 100) if total else 0
                    self.progress["value"] = pct
                    self.status_var.set(f"Processing {done}/{total} ({pct}%)...")
                elif kind == "done":
                    self._set_running(False, args[0])
                elif kind == "error":
                    messagebox.showerror("Error", args[0])
                    self._set_running(False, "Failed.")
        except queue.Empty:
            pass
        self.root.after(80, self._poll_queue)

    def _reset_stats(self):
        for var in self.stat_vars.values():
            var.set("0")
        self.progress["value"] = 0

    def _start_check(self):
        if self.is_running:
            return
        if not self.selected_source_path:
            messagebox.showwarning("Select Cookies First", "Please select a cookies folder, .zip, or .rar file first (Step 1).")
            return
        results_dir = self._get_results_dir()
        if not results_dir:
            return
        self.stop_event.clear()
        self._reset_stats()
        self._set_running(True, "Preparing cookie files...")
        threading.Thread(target=self._worker_check, args=(results_dir,), daemon=True).start()

    def _worker_check(self, results_dir: str):
        try:
            root_path = self._prepare_cookie_root()
            if not root_path:
                self._emit("done", "Ready.")
                return

            cookie_files = find_cookie_files(root_path, results_dir_name="__none__")
            if not cookie_files:
                self._emit("log", "[!] No cookie .txt files found in the selected source.", "red")
                self._emit("done", "No cookie .txt files found.")
                return

            self._emit("log", f"[*] Found {len(cookie_files)} cookie file(s). Parsing...", "green")
            accounts = []
            for fpath in cookie_files:
                accounts.extend(parse_accounts_from_file(fpath))
            accounts = dedupe_accounts_by_sp_dc(accounts)

            total = len(accounts)
            if total == 0:
                self._emit("log", "[!] No valid Spotify cookies found in those files.", "red")
                self._emit("done", "No valid cookies found.")
                return

            os.makedirs(results_dir, exist_ok=True)
            for fname in ("manager.txt", "invited.txt", "individual.txt", "student.txt", "free.txt", "expired.txt"):
                with open(os.path.join(results_dir, fname), "w", encoding="utf-8"):
                    pass

            self._emit("stat", "TOTAL", total)
            self._emit("log", f"[*] Checking {total} unique account(s) with {NUM_THREADS} threads...", "green")

            counts = {"MANAGER": 0, "INVITED": 0, "INDIVIDUAL": 0, "STUDENT": 0, "FREE": 0, "EXPIRED": 0}
            done = 0

            with ThreadPoolExecutor(max_workers=NUM_THREADS) as executor:
                futures = [
                    executor.submit(check_single_account, idx, total, acc)
                    for idx, acc in enumerate(accounts, 1)
                ]
                for fut in as_completed(futures):
                    if self.stop_event.is_set():
                        break
                    res = fut.result()
                    save_account_check(res, results_dir=results_dir)
                    done += 1
                    st = res["status"]
                    if st in counts:
                        counts[st] += 1
                        self._emit("stat", st, counts[st])
                    else:
                        counts["EXPIRED"] += 1
                        self._emit("stat", "EXPIRED", counts["EXPIRED"])

                    tag = {
                        "MANAGER": "green",
                        "INVITED": "blue",
                        "INDIVIDUAL": "purple",
                        "STUDENT": "yellow",
                        "FREE": "muted",
                    }.get(st, "red")
                    self._emit(
                        "log",
                        f"[{done}/{total}] {st:<10} | {res['email']} | {res['country']} | {res['plan_name']}",
                        tag,
                    )
                    self._emit("progress", done, total)

            self._emit("log", f"[✓] Check complete. Results saved in {results_dir}", "green")
            self._emit("done", f"Check complete ({done}/{total} accounts processed).")
        except Exception as e:
            self._emit("log", f"[!] Error: {e}", "red")
            self._emit("error", str(e))

    def _start_upgrade(self):
        if self.is_running:
            return
        results_dir = self._get_results_dir()
        if not results_dir:
            return
        self.stop_event.clear()
        self.progress["value"] = 0
        self._set_running(True, "Running /upgrade...")
        threading.Thread(target=self._worker_upgrade, args=(results_dir,), daemon=True).start()

    def _worker_upgrade(self, results_dir: str):
        try:
            dry_run = self.dry_run_var.get()
            cookie_file = resolve_individuals_file(None, results_dir=results_dir)
            if not cookie_file:
                self._emit("log", f"[!] Could not find {os.path.join(results_dir, 'individual.txt')}. Run /check first.", "red")
                self._emit("done", "Missing individual.txt.")
                return

            accounts = dedupe_accounts_by_sp_dc(parse_accounts_from_file(cookie_file))
            total = len(accounts)
            if total == 0:
                self._emit("log", "[!] No accounts found in individual.txt.", "yellow")
                self._emit("done", "No individual accounts to upgrade.")
                return

            self._emit("log", f"[*] Phase 1: Checking {total} account(s) for Family upgrade...", "green")
            check_results = []
            done = 0

            with ThreadPoolExecutor(max_workers=NUM_THREADS) as executor:
                futures = [
                    executor.submit(check_single_upgrade_account, i, total, acc, dry_run)
                    for i, acc in enumerate(accounts, 1)
                ]
                for fut in as_completed(futures):
                    if self.stop_event.is_set():
                        break
                    res = fut.result()
                    if res["status"] == "MANAGER" and not dry_run:
                        _save_upgraded_manager(res, results_dir=results_dir)
                    check_results.append(res)
                    done += 1
                    tag = {
                        "UPGRADE": "purple",
                        "MANAGER": "green",
                        "SKIPPED": "yellow",
                    }.get(res["status"], "red")
                    self._emit(
                        "log",
                        f"[{done}/{total}] {res['status']:<8} | {res.get('email', 'Unknown')} | {res.get('reason', res.get('plan_name', ''))}",
                        tag,
                    )
                    self._emit("progress", done, total)

            upgrade_ready = [r for r in check_results if r["status"] == "UPGRADE"]
            if not upgrade_ready or self.stop_event.is_set():
                self._emit("done", f"Upgrade check complete ({len(upgrade_ready)} upgradeable).")
                return

            self._emit("log", f"[*] Phase 2: Upgrading {len(upgrade_ready)} eligible account(s)...", "purple")
            upgraded_ok = 0
            for idx, item in enumerate(upgrade_ready, 1):
                if self.stop_event.is_set():
                    break
                out = implant_single_upgrade(item, dry_run=dry_run, results_dir=results_dir)
                ok = out.get("status") in ("UPGRADED", "DRY_RUN", "MANAGER")
                if ok:
                    upgraded_ok += 1
                self._emit(
                    "log",
                    f"[Upgrade {idx}/{len(upgrade_ready)}] {out.get('status')} | {out.get('email', 'Unknown')} | {out.get('reason', '')}",
                    "green" if ok else "red",
                )
                self._emit("progress", idx, len(upgrade_ready))

            self._emit("done", f"Upgrade finished ({upgraded_ok}/{len(upgrade_ready)} succeeded).")
        except Exception as e:
            self._emit("log", f"[!] Upgrade error: {e}", "red")
            self._emit("error", str(e))

    def _start_link_gen(self):
        if self.is_running:
            return
        results_dir = self._get_results_dir()
        if not results_dir:
            return
        self.stop_event.clear()
        self.progress["value"] = 0
        self._set_running(True, "Generating Family invite links...")
        threading.Thread(target=self._worker_link_gen, args=(results_dir,), daemon=True).start()

    def _worker_link_gen(self, results_dir: str):
        try:
            manager_file = os.path.join(results_dir, "manager.txt")
            if not os.path.exists(manager_file):
                self._emit("log", f"[!] No {manager_file} found. Run /check first.", "red")
                self._emit("done", "Missing manager.txt.")
                return

            accounts = dedupe_accounts_by_sp_dc(parse_accounts_from_file(manager_file))
            total = len(accounts)
            if total == 0:
                self._emit("log", "[!] No manager accounts found in manager.txt.", "yellow")
                self._emit("done", "No manager accounts found.")
                return

            self._emit("log", f"[*] Extracting Family invite links for {total} manager(s)...", "blue")
            links_results = []
            success_count = 0

            for idx, acc in enumerate(accounts, 1):
                if self.stop_event.is_set():
                    break
                r = generate_link_for_manager(idx, total, acc)
                links_results.append(r)
                if r["status"] == "SUCCESS":
                    success_count += 1
                    self._emit(
                        "log",
                        f"[{idx}/{total}] {r['email']} | Slots: {r['available_slots']}/{r['capacity']} | {r['invite_link']}",
                        "green",
                    )
                else:
                    self._emit("log", f"[{idx}/{total}] {r['email']} | Expired / Inactive", "red")
                self._emit("progress", idx, total)

            links_txt = os.path.join(results_dir, "links.txt")
            links_json = os.path.join(results_dir, "links.json")
            with open(links_txt, "w", encoding="utf-8") as f:
                for r in links_results:
                    if r["status"] == "SUCCESS":
                        f.write(f"Email: {r['email']}\n")
                        f.write(f"Address: {r['address']}\n")
                        f.write(f"Slots: {r['available_slots']} Free / {r['capacity']} Max\n")
                        f.write(f"Link: {r['invite_link']}\n")
                        f.write(f"Upcoming Payment: {r.get('upcoming_payment', 'None')}\n")
                        f.write("=" * 60 + "\n\n")

            with open(links_json, "w", encoding="utf-8") as f:
                json.dump(links_results, f, indent=2, ensure_ascii=False)

            self._emit("log", f"[✓] Saved {success_count} invite link(s) to {links_txt} & links.json", "green")
            self._emit("done", f"Link generation complete ({success_count}/{total} active).")
        except Exception as e:
            self._emit("log", f"[!] Link Gen error: {e}", "red")
            self._emit("error", str(e))

    def _on_exit(self):
        self.stop_event.set()
        self._clear_temp_extract()
        self.root.destroy()


def launch_gui():
    root = tk.Tk()
    SpotifyToolsApp(root)
    root.mainloop()


if __name__ == "__main__":
    launch_gui()
