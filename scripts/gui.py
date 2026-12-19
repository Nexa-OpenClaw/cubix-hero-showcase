#!/usr/bin/env python3
"""Modern Edge WebView2 desktop GUI (pywebview) for Spotify-Tools."""

import io
import json
import os
import re
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
import webview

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


class SpotifyWebAPI:
    """Python backend exposed to the WebView2 UI via window.pywebview.api."""

    def __init__(self):
        self.window: webview.Window | None = None
        self.selected_source_path = ""
        self.selected_source_type = ""  # "folder" or "file"
        self.selected_output_dir = ""
        self.is_running = False
        self.stop_event = threading.Event()

    def _eval(self, js_call: str):
        if self.window:
            try:
                self.window.evaluate_js(js_call)
            except Exception:
                pass

    def _log(self, msg: str, tone: str = ""):
        self._eval(f"window.uiAppendLog({json.dumps(msg)}, {json.dumps(tone)})")

    def _set_stat(self, key: str, val: int):
        self._eval(f"window.uiSetStat({json.dumps(key)}, {int(val)})")

    def _set_progress(self, done: int, total: int, status: str = ""):
        self._eval(f"window.uiSetProgress({int(done)}, {int(total)}, {json.dumps(status)})")

    def _set_running(self, running: bool, status: str = ""):
        self.is_running = running
        self._eval(f"window.uiSetRunning({json.dumps(running)}, {json.dumps(status)})")

    def _alert(self, msg: str):
        self._eval(f"window.uiAlert({json.dumps(msg)})")

    def select_input_folder(self):
        if self.is_running or not self.window:
            return {"path": ""}
        dlg = webview.FileDialog.FOLDER if hasattr(webview, "FileDialog") else webview.FOLDER_DIALOG
        res = self.window.create_file_dialog(dlg)
        if not res:
            return {"path": ""}
        folder = res[0]
        self.selected_source_path = folder
        self.selected_source_type = "folder"
        self._log(f"Selected input folder: {folder}", "green")
        return {"path": folder}

    def select_input_file(self):
        if self.is_running or not self.window:
            return {"path": ""}
        dlg = webview.FileDialog.OPEN if hasattr(webview, "FileDialog") else webview.OPEN_DIALOG
        res = self.window.create_file_dialog(
            dlg,
            allow_multiple=False,
            file_types=("Text files (*.txt)", "All files (*.*)"),
        )
        if not res:
            return {"path": ""}
        fpath = res[0]
        self.selected_source_path = fpath
        self.selected_source_type = "file"
        self._log(f"Selected input file: {fpath}", "green")
        return {"path": fpath}

    def select_output_folder(self):
        if self.is_running or not self.window:
            return {"path": ""}
        dlg = webview.FileDialog.FOLDER if hasattr(webview, "FileDialog") else webview.FOLDER_DIALOG
        res = self.window.create_file_dialog(dlg)
        if not res:
            return {"path": ""}
        folder = res[0]
        self.selected_output_dir = folder
        results_dir = os.path.join(folder, "results")
        self._log(f"Selected output folder: {results_dir}", "blue")
        return {"path": results_dir}

    def _get_results_dir(self) -> str | None:
        if not self.selected_output_dir:
            self._alert("Select an Output Folder first (Step 2)")
            return None
        results_dir = os.path.join(self.selected_output_dir, "results")
        os.makedirs(results_dir, exist_ok=True)
        return results_dir

    def _resolve_cookie_files(self) -> list[str] | None:
        if not self.selected_source_path:
            self._alert("Select an Input Folder or .txt file first (Step 1)")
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
        if self.window:
            self.window.destroy()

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
        self._eval("window.uiResetStats()")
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
                        manager_accounts.append({"cookies": res.get("cookies") or accounts[res["index"] - 1]["cookies"], "raw": res["raw"]})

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
        self._eval("window.uiClearLinks()")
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

            # Remove any intermediate manager.txt created by upgrade.py so results/ stays clean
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
                        self._eval(
                            f"window.uiAddLinkCard({json.dumps(r['email'])}, {json.dumps(slots_text)}, {json.dumps(r['invite_link'])})"
                        )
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
        self._eval("window.uiClearLinks()")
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
                    self._eval(
                        f"window.uiAddLinkCard({json.dumps(r['email'])}, {json.dumps(slots_text)}, {json.dumps(r['invite_link'])})"
                    )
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


def launch_gui():
    if sys.stdout is None:
        sys.stdout = io.StringIO()
    if sys.stderr is None:
        sys.stderr = io.StringIO()

    api = SpotifyWebAPI()
    ui_path = _resolve_ui_html()
    with open(ui_path, "r", encoding="utf-8") as f:
        ui_html = f.read()

    window = webview.create_window(
        "Spotify Upgrader",
        html=ui_html,
        js_api=api,
        width=1140,
        height=680,
        min_size=(860, 580),
        background_color="#080809",
    )
    api.window = window
    webview.start(debug=False)


if __name__ == "__main__":
    launch_gui()
