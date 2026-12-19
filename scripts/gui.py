#!/usr/bin/env python3
"""Local HTTP + Microsoft Edge (--app) desktop GUI for Spotify Upgrader."""

import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import webbrowser
from concurrent.futures import ThreadPoolExecutor, as_completed
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse
import tkinter as tk
from tkinter import filedialog

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from core import (  # noqa: E402
    NUM_THREADS,
    dedupe_accounts_by_sp_dc,
    find_cookie_files,
    parse_accounts_from_file,
)
from check import check_single_account  # noqa: E402
from link_gen import generate_link_for_manager  # noqa: E402
from upgrade import (  # noqa: E402
    check_single_upgrade_account,
    implant_single_upgrade,
)


def _resolve_ui_html() -> str:
    """Finds ui.html whether running from source or Nuitka onefile."""
    candidates = [
        os.path.join(_HERE, "ui.html"),
        os.path.join(_HERE, "scripts", "ui.html"),
        os.path.join(os.path.dirname(_HERE), "scripts", "ui.html"),
    ]
    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        candidates.append(os.path.join(exe_dir, "scripts", "ui.html"))
        candidates.append(os.path.join(exe_dir, "ui.html"))
    for path in candidates:
        if os.path.isfile(path):
            return path
    raise FileNotFoundError(f"Could not locate ui.html (checked: {candidates})")


def _pick_folder(title: str) -> str:
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        folder = filedialog.askdirectory(title=title, parent=root)
        return folder or ""
    finally:
        root.destroy()


def _pick_file(title: str) -> str:
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        fpath = filedialog.askopenfilename(
            title=title,
            filetypes=[("Text files", "*.txt"), ("All files", "*.*")],
            parent=root,
        )
        return fpath or ""
    finally:
        root.destroy()


def _find_app_browser() -> str | None:
    """Finds Microsoft Edge or Google Chrome for --app mode on Windows/Linux."""
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe"),
        shutil.which("msedge"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        shutil.which("google-chrome"),
        shutil.which("chromium"),
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


class SpotifyBackend:
    """Thread-safe backend state and workers for Spotify Upgrader."""

    def __init__(self):
        self.selected_source_path = ""
        self.selected_source_type = ""  # "folder" or "file"
        self.selected_output_dir = ""
        self.is_running = False
        self.stop_event = threading.Event()
        self.shutdown_event = threading.Event()
        self._lock = threading.Lock()
        self._events: list[dict] = []
        self._dialog_lock = threading.Lock()

    def push_event(self, kind: str, **payload):
        with self._lock:
            self._events.append({"id": len(self._events) + 1, "kind": kind, **payload})

    def get_events_since(self, since_id: int) -> list[dict]:
        with self._lock:
            if since_id < 0:
                since_id = 0
            return self._events[since_id:]

    def _log(self, msg: str, tone: str = ""):
        self.push_event("log", msg=msg, tone=tone)

    def _set_progress(self, done: int, total: int, status: str = ""):
        self.push_event("progress", done=int(done), total=int(total), status=status)

    def _set_running(self, running: bool, status: str = ""):
        self.is_running = running
        self.push_event("running", running=running, status=status)

    def _alert(self, msg: str):
        self.push_event("alert", msg=msg)

    def select_input_folder(self) -> dict:
        if self.is_running:
            return {"path": ""}
        with self._dialog_lock:
            folder = _pick_folder("Select Input Cookies Folder")
        if not folder:
            return {"path": ""}
        self.selected_source_path = folder
        self.selected_source_type = "folder"
        self._log(f"Selected input folder: {folder}", "green")
        return {"path": folder}

    def select_input_file(self) -> dict:
        if self.is_running:
            return {"path": ""}
        with self._dialog_lock:
            fpath = _pick_file("Select Input Cookies File (.txt)")
        if not fpath:
            return {"path": ""}
        self.selected_source_path = fpath
        self.selected_source_type = "file"
        self._log(f"Selected input file: {fpath}", "green")
        return {"path": fpath}

    def select_output_folder(self) -> dict:
        if self.is_running:
            return {"path": ""}
        with self._dialog_lock:
            folder = _pick_folder("Select Output Folder (creates 'results/' inside)")
        if not folder:
            return {"path": ""}
        self.selected_output_dir = folder
        results_dir = os.path.join(folder, "results")
        self._log(f"Selected output folder: {results_dir}", "blue")
        return {"path": results_dir}

    def _get_results_dir(self) -> str | None:
        if not self.selected_output_dir:
            self._alert("Select an Output Folder first")
            return None
        results_dir = os.path.join(self.selected_output_dir, "results")
        os.makedirs(results_dir, exist_ok=True)
        return results_dir

    def _resolve_cookie_files(self) -> list[str] | None:
        if not self.selected_source_path:
            self._alert("Select an Input Folder or .txt file first")
            return None
        if self.selected_source_type == "file":
            if not os.path.isfile(self.selected_source_path):
                self._alert("Selected cookies file no longer exists")
                return None
            return [self.selected_source_path]
        if self.selected_source_type == "folder":
            if not os.path.isdir(self.selected_source_path):
                self._alert("Selected cookies folder no longer exists")
                return None
            return find_cookie_files(self.selected_source_path, results_dir_name="__none__")
        return None

    def open_results_dir(self):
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
            self._alert(str(e))

    def stop_current(self):
        self.stop_event.set()
        self._log("Stopping after in-flight requests finish...", "yellow")

    def exit_app(self):
        self.stop_event.set()
        self.shutdown_event.set()

    def _save_manager_cookie(self, manager_dir: str, idx: int, email: str, country: str, plan: str, raw: str):
        os.makedirs(manager_dir, exist_ok=True)
        safe_email = re.sub(r"[^a-zA-Z0-9._-]+", "_", email or "unknown").strip("_") or "unknown"
        fname = f"manager_{idx:03d}_{safe_email[:40]}.txt"
        fpath = os.path.join(manager_dir, fname)
        with open(fpath, "w", encoding="utf-8") as f:
            f.write(f"Email: {email}\nCountry: {country}\nPlan: {plan}\n{raw.strip()}\n")

    def _write_links_txt(self, results_dir: str, links_results: list[dict]) -> int:
        links_txt = os.path.join(results_dir, "links.txt")
        success_count = 0
        with open(links_txt, "w", encoding="utf-8") as f:
            for r in links_results:
                if r.get("status") == "SUCCESS" and r.get("invite_link"):
                    success_count += 1
                    f.write(f"Link: {r['invite_link']}\n")
                    f.write(f"Address: {r.get('address', 'Not found')}\n")
                    f.write(f"Capacity: {r.get('available_slots', 0)} Free / {r.get('capacity', 6)} Max\n")
                    f.write("=" * 40 + "\n\n")
        return success_count

    def start_check(self):
        if self.is_running:
            return
        if not self.selected_source_path:
            self._alert("Select an Input Folder or .txt file first")
            return
        results_dir = self._get_results_dir()
        if not results_dir:
            return
        self.stop_event.clear()
        self.push_event("reset")
        self._set_running(True, "Scanning cookies...")
        threading.Thread(target=self._worker_check, args=(results_dir,), daemon=True).start()

    def _worker_check(self, results_dir: str):
        try:
            cookie_files = self._resolve_cookie_files()
            if not cookie_files:
                self._log("[!] No cookie .txt files found in selected source.", "red")
                self._set_running(False, "No cookie .txt files found.")
                return

            self._log(f"[*] Found {len(cookie_files)} cookie file(s). Parsing...", "green")
            accounts = []
            for fpath in cookie_files:
                accounts.extend(parse_accounts_from_file(fpath))
            accounts = dedupe_accounts_by_sp_dc(accounts)

            total = len(accounts)
            if total == 0:
                self._log("[!] No valid Spotify cookies found.", "red")
                self._set_running(False, "No valid cookies found.")
                return

            self._log(f"[*] Scanning {total} unique account(s) with {NUM_THREADS} threads...", "green")
            manager_dir = os.path.join(results_dir, "manager cookies")
            manager_accounts = []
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
                    done += 1
                    st = res["status"]
                    if st == "MANAGER":
                        idx_m = len(manager_accounts) + 1
                        self._save_manager_cookie(
                            manager_dir, idx_m, res["email"], res["country"], res["plan_name"], res["raw"]
                        )
                        manager_accounts.append({"cookies": accounts[res["index"] - 1]["cookies"], "raw": res["raw"]})

                    tone = {
                        "MANAGER": "green",
                        "INVITED": "blue",
                        "INDIVIDUAL": "purple",
                        "STUDENT": "yellow",
                        "FREE": "muted",
                    }.get(st, "red")
                    self._log(
                        f"[{done}/{total}] {st:<10} | {res['email']} | {res['country']} | {res['plan_name']}",
                        tone,
                    )
                    self._set_progress(done, total, f"Scanning {done}/{total}...")

            if manager_accounts and not self.stop_event.is_set():
                self._log(f"[*] Extracting links for {len(manager_accounts)} manager(s)...", "blue")
                links_results = [
                    generate_link_for_manager(i, len(manager_accounts), acc)
                    for i, acc in enumerate(manager_accounts, 1)
                ]
                saved_links = self._write_links_txt(results_dir, links_results)
                self._log(f"[✓] Saved {len(manager_accounts)} manager(s) & {saved_links} link(s) to results/", "green")

            self._set_running(False, f"Scan complete ({done}/{total}).")
        except Exception as e:
            self._log(f"[!] Error: {e}", "red")
            self._set_running(False, "Scan failed.")

    def start_upgrade(self, dry_run: bool = False):
        if self.is_running:
            return
        if not self.selected_source_path:
            self._alert("Select an Input Folder or .txt file first")
            return
        results_dir = self._get_results_dir()
        if not results_dir:
            return
        self.stop_event.clear()
        self.push_event("clear_links")
        self._set_progress(0, 100, "Scanning cookies...")
        self._set_running(True, "Scanning for Individual accounts...")
        threading.Thread(target=self._worker_upgrade, args=(results_dir, bool(dry_run)), daemon=True).start()

    def _worker_upgrade(self, results_dir: str, dry_run: bool):
        try:
            cookie_files = self._resolve_cookie_files()
            if not cookie_files:
                self._log("[!] No cookie .txt files found in selected source.", "red")
                self._set_running(False, "No cookie .txt files found.")
                return

            accounts = []
            for fpath in cookie_files:
                accounts.extend(parse_accounts_from_file(fpath))
            accounts = dedupe_accounts_by_sp_dc(accounts)

            total = len(accounts)
            if total == 0:
                self._log("[!] No valid Spotify cookies found.", "yellow")
                self._set_running(False, "No valid cookies found.")
                return

            self._log(f"[*] Phase 1: Scanning {total} account(s) for Individual plans...", "green")
            check_results = []
            manager_entries = []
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
                    check_results.append(res)
                    if res["status"] == "MANAGER":
                        manager_entries.append(res)
                    done += 1
                    tone = {
                        "UPGRADE": "purple",
                        "MANAGER": "green",
                        "SKIPPED": "yellow",
                    }.get(res["status"], "red")
                    self._log(
                        f"[{done}/{total}] {res['status']:<8} | {res.get('email', 'Unknown')} | {res.get('reason', res.get('plan_name', ''))}",
                        tone,
                    )
                    self._set_progress(done, total, f"Scanning {done}/{total}...")

            upgrade_ready = [r for r in check_results if r["status"] == "UPGRADE"]
            if upgrade_ready and not self.stop_event.is_set():
                self._log(f"[*] Phase 2: Upgrading {len(upgrade_ready)} Individual account(s) to Family...", "purple")
                for idx, item in enumerate(upgrade_ready, 1):
                    if self.stop_event.is_set():
                        break
                    out = implant_single_upgrade(item, dry_run=dry_run, results_dir=results_dir)
                    st = out.get("status")
                    ok = st in ("UPGRADED", "DRY_RUN", "MANAGER")
                    if st in ("UPGRADED", "MANAGER") and not dry_run:
                        manager_entries.append(out)
                    self._log(
                        f"[Upgrade {idx}/{len(upgrade_ready)}] {st} | {out.get('email', 'Unknown')} | {out.get('reason', '')}",
                        "green" if ok else "red",
                    )
                    self._set_progress(idx, len(upgrade_ready), f"Upgrading {idx}/{len(upgrade_ready)}...")
            else:
                self._log("[*] No upgradeable Individual accounts found.", "yellow")

            extra_mgr_txt = os.path.join(results_dir, "manager.txt")
            if os.path.exists(extra_mgr_txt):
                try:
                    os.remove(extra_mgr_txt)
                except Exception:
                    pass

            if manager_entries and not dry_run and not self.stop_event.is_set():
                manager_dir = os.path.join(results_dir, "manager cookies")
                links_results = []
                total_mgr = len(manager_entries)
                self._log(f"[*] Phase 3: Saving {total_mgr} manager cookie(s) & extracting links...", "blue")
                for idx, m in enumerate(manager_entries, 1):
                    if self.stop_event.is_set():
                        break
                    raw = m.get("raw", "")
                    cookies = m.get("cookies") or {}
                    self._save_manager_cookie(
                        manager_dir,
                        idx,
                        m.get("email", "Unknown"),
                        m.get("country", "Unknown"),
                        m.get("plan_name", "Premium Family"),
                        raw,
                    )
                    r = generate_link_for_manager(idx, total_mgr, {"cookies": cookies, "raw": raw})
                    links_results.append(r)
                    if r["status"] == "SUCCESS":
                        slots_text = f"{r['available_slots']}/{r['capacity']} Free"
                        self.push_event("link", email=r["email"], slots=slots_text, link=r["invite_link"])
                        self._log(f"[Link {idx}/{total_mgr}] {r['invite_link']} | {r['address']} | {slots_text}", "green")
                    self._set_progress(idx, total_mgr, f"Saving {idx}/{total_mgr}...")

                saved_links = self._write_links_txt(results_dir, links_results)
                self._log(f"[✓] Saved to 'manager cookies/' ({total_mgr}) & 'links.txt' ({saved_links})", "green")
                self._set_running(False, f"Done ({total_mgr} managers, {saved_links} links).")
            else:
                self._set_running(False, "Upgrade pipeline finished.")
        except Exception as e:
            self._log(f"[!] Upgrade error: {e}", "red")
            self._set_running(False, "Upgrade failed.")

    def start_link_gen(self):
        if self.is_running:
            return
        results_dir = self._get_results_dir()
        if not results_dir:
            return
        self.stop_event.clear()
        self.push_event("clear_links")
        self._set_progress(0, 100, "Generating Family invite links...")
        self._set_running(True, "Generating Family invite links...")
        threading.Thread(target=self._worker_link_gen, args=(results_dir,), daemon=True).start()

    def _worker_link_gen(self, results_dir: str):
        try:
            manager_dir = os.path.join(results_dir, "manager cookies")
            cookie_files = find_cookie_files(manager_dir, results_dir_name="__none__") if os.path.isdir(manager_dir) else []
            if not cookie_files:
                self._log(f"[!] No manager cookies found in {manager_dir}. Run Upgrade first.", "red")
                self._set_running(False, "No manager cookies found.")
                return

            accounts = []
            for fpath in cookie_files:
                accounts.extend(parse_accounts_from_file(fpath))
            accounts = dedupe_accounts_by_sp_dc(accounts)

            total = len(accounts)
            if total == 0:
                self._log("[!] No valid manager cookies found.", "yellow")
                self._set_running(False, "No manager cookies found.")
                return

            self._log(f"[*] Extracting Family invite links for {total} manager(s)...", "blue")
            links_results = []
            for idx, acc in enumerate(accounts, 1):
                if self.stop_event.is_set():
                    break
                r = generate_link_for_manager(idx, total, acc)
                links_results.append(r)
                if r["status"] == "SUCCESS":
                    slots_text = f"{r['available_slots']}/{r['capacity']} Free"
                    self.push_event("link", email=r["email"], slots=slots_text, link=r["invite_link"])
                    self._log(
                        f"[{idx}/{total}] {r['invite_link']} | {r['address']} | {slots_text}",
                        "green",
                    )
                else:
                    self._log(f"[{idx}/{total}] {r['email']} | Expired / Inactive", "red")
                self._set_progress(idx, total, f"Extracting links {idx}/{total}...")

            saved_links = self._write_links_txt(results_dir, links_results)
            self._log(f"[✓] Saved {saved_links} link(s) to {os.path.join(results_dir, 'links.txt')}", "green")
            self._set_running(False, f"Link generation complete ({saved_links}/{total} active).")
        except Exception as e:
            self._log(f"[!] Link Gen error: {e}", "red")
            self._set_running(False, "Link generation failed.")


def _make_handler(backend: SpotifyBackend, ui_bytes: bytes):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def _send_json(self, data: dict, code: int = 200):
            body = json.dumps(data).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            try:
                return json.loads(raw.decode("utf-8"))
            except Exception:
                return {}

        def do_GET(self):
            parsed = urlparse(self.path)
            if parsed.path == "/":
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(ui_bytes)))
                self.end_headers()
                self.wfile.write(ui_bytes)
                return
            if parsed.path == "/api/events":
                qs = parse_qs(parsed.query)
                since = int((qs.get("since") or ["0"])[0])
                events = backend.get_events_since(since)
                self._send_json({"events": events})
                return
            self.send_error(404)

        def do_POST(self):
            path = urlparse(self.path).path
            if path == "/api/select-input-folder":
                self._send_json(backend.select_input_folder())
            elif path == "/api/select-input-file":
                self._send_json(backend.select_input_file())
            elif path == "/api/select-output-folder":
                self._send_json(backend.select_output_folder())
            elif path == "/api/start-check":
                backend.start_check()
                self._send_json({"ok": True})
            elif path == "/api/start-upgrade":
                data = self._read_json()
                backend.start_upgrade(bool(data.get("dry_run", False)))
                self._send_json({"ok": True})
            elif path == "/api/start-link-gen":
                backend.start_link_gen()
                self._send_json({"ok": True})
            elif path == "/api/stop":
                backend.stop_current()
                self._send_json({"ok": True})
            elif path == "/api/open-results":
                backend.open_results_dir()
                self._send_json({"ok": True})
            elif path == "/api/exit":
                self._send_json({"ok": True})
                backend.exit_app()
            else:
                self.send_error(404)

    return Handler


def launch_gui():
    if sys.stdout is None:
        sys.stdout = io.StringIO()
    if sys.stderr is None:
        sys.stderr = io.StringIO()

    ui_path = _resolve_ui_html()
    with open(ui_path, "rb") as f:
        ui_bytes = f.read()

    backend = SpotifyBackend()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(backend, ui_bytes))
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}/"

    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()

    profile_dir = tempfile.mkdtemp(prefix="spotify_upgrader_ui_")
    browser_exe = _find_app_browser()
    proc = None
    try:
        if browser_exe:
            proc = subprocess.Popen([
                browser_exe,
                f"--app={url}",
                "--window-size=1140,700",
                f"--user-data-dir={profile_dir}",
                "--no-first-run",
                "--no-default-browser-check",
            ])
            while proc.poll() is None and not backend.shutdown_event.is_set():
                backend.shutdown_event.wait(0.25)
        else:
            webbrowser.open(url)
            backend.shutdown_event.wait()
    finally:
        backend.stop_event.set()
        if proc and proc.poll() is None:
            proc.terminate()
        server.shutdown()
        server.server_close()
        shutil.rmtree(profile_dir, ignore_errors=True)


if __name__ == "__main__":
    launch_gui()
