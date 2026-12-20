#!/usr/bin/env python3
import json
import os
import sys
import threading

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import webview

from core import RESULTS_DIR, find_cookie_files
from check import run_check_cookies
from link_gen import run_link_generator
from upgrade import run_upgrade_accounts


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

    def _log(self, msg: str):
        self._eval(f"appendLog({json.dumps(str(msg))})")

    def _progress(self, pct: float, status: str):
        self._eval(f"setProgress({pct:.1f}, {json.dumps(str(status))})")

    def _stats(self, active: int, dead: int, done: int, total: int):
        pct = (done / total * 100.0) if total > 0 else 0.0
        self._eval(f"setScanStats({int(active)}, {int(dead)}, {pct:.1f})")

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
                self._log("[!] A scan is already running.")
                return False
            self._running = True

        target = input_path.strip() if input_path else ""
        results_dir = output_path.strip() if output_path else self._results_dir
        os.makedirs(results_dir, exist_ok=True)
        self._results_dir = results_dir

        def worker():
            try:
                if not target:
                    self._log("[!] Please select an input folder or .txt file first.")
                    self._progress(0, "Idle")
                    return

                self._stats(0, 0, 0, 1)
                self._log(f"[*] Step 1/3: Scanning cookies in {target}")
                self._log(f"[*] Output folder: {results_dir}")

                def check_progress(done, total, _status):
                    pct = (done / total * 50.0) if total > 0 else 0.0
                    self._progress(pct, f"Scanning {done}/{total}")

                check_res = run_check_cookies(
                    target_path=target,
                    results_dir=results_dir,
                    interactive=False,
                    progress_cb=check_progress,
                    log_cb=self._log,
                    stats_cb=self._stats,
                    save_files=False,
                )

                check_res = check_res or {}
                individual_accounts = check_res.get("individual_accounts", [])
                manager_accounts = check_res.get("manager_accounts", [])
                upgraded_accounts = []

                if individual_accounts:
                    self._log(f"[*] Step 2/3: Found {len(individual_accounts)} Individual account(s). Preparing upgrade...")

                    def upg_progress(done, total, status):
                        pct = 50.0 + ((done / total * 30.0) if total > 0 else 0.0)
                        self._progress(pct, status)

                    upg_res = run_upgrade_accounts(
                        dry_run=False,
                        auto_confirm=True,
                        interactive=False,
                        results_dir=results_dir,
                        progress_cb=upg_progress,
                        log_cb=self._log,
                        accounts_override=individual_accounts,
                        save_to_new_manager=True,
                    )
                    upgraded_accounts = (upg_res or {}).get("upgraded_accounts", [])
                else:
                    self._log("[*] Step 2/3: No Individual plan cookies found to upgrade.")
                    self._progress(80.0, "Skipping upgrade")

                all_managers = manager_accounts + upgraded_accounts
                if all_managers:
                    self._log("[*] Step 3/3: Generating family invite links (Link, Address, Capacity)...")

                    def link_progress(done, total, status):
                        pct = 80.0 + ((done / total * 20.0) if total > 0 else 0.0)
                        self._progress(pct, f"Links {done}/{total}")

                    run_link_generator(
                        results_dir=results_dir,
                        interactive=False,
                        progress_cb=link_progress,
                        log_cb=self._log,
                        accounts_override=all_managers,
                        write_json=False,
                    )
                else:
                    self._log("[*] Step 3/3: No Manager accounts found for link generation.")

                self._progress(100.0, "Done")
                self._log("[+] All steps completed!")
            except Exception as e:
                self._log(f"[!] Error: {e}")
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
