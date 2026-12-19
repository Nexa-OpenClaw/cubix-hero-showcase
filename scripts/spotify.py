#!/usr/bin/env python3
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from core import *  # noqa: F401,F403

from check import run_check_cookies
from link_gen import run_link_generator
from upgrade import run_upgrade_accounts
from gui import launch_gui


# ---------------------------------------------------------------------------
# MAIN INTERACTIVE MENU & OPTIONAL CLI ENTRYPOINT
# ---------------------------------------------------------------------------
def main():
    if len(sys.argv) > 1:
        parser = argparse.ArgumentParser(description="Spotify Multi-Tool Suite")
        parser.add_argument("--upgrade", action="store_true", help="Run /upgrade (check & upgrade accounts from results/individual.txt)")
        parser.add_argument("--path", "-p", default=None, help="Cookie file or folder path for --upgrade")
        parser.add_argument("--dry-run", action="store_true", help="Test without modifying accounts")
        parser.add_argument("--yes", "-y", action="store_true", help="Skip confirmation prompt")
        parser.add_argument("--results-dir", default=RESULTS_DIR, help="Directory to store results")
        args = parser.parse_args()
        if args.upgrade:
            run_upgrade_accounts(
                target_path=args.path,
                dry_run=args.dry_run,
                auto_confirm=True,
                interactive=False,
                results_dir=args.results_dir,
            )
            return
        parser.print_help()
        return

    try:
        launch_gui()
    except Exception as exc:
        import traceback
        err_msg = f"Failed to start Spotify Multi-Tool Suite:\n\n{exc}\n\n{traceback.format_exc()}"
        if os.name == "nt":
            try:
                import ctypes
                ctypes.windll.user32.MessageBoxW(0, err_msg, "Spotify Multi-Tool Suite - Startup Error", 0x10)
            except Exception:
                pass
        sys.stderr.write(err_msg + "\n")
        sys.exit(1)
    return
    options = [
        ("check", "/check    - Check cookies & account details"),
        ("upgrade", "/upgrade  - Upgrade accounts to Premium Family"),
        ("link-gen", "/link-gen - Generate family invite links"),
        ("exit", "/exit     - Exit program"),
    ]
    selected_index = 0
    max_label_w = max(len(opt[1]) for opt in options)

    while True:
        clear_console()
        render_banner()

        term_w = get_terminal_width()
        menu_block_w = max_label_w + 6
        margin = " " * max(0, (term_w - menu_block_w) // 2)

        prompt_str = f"{WHITE_BOLD}Use ↑ / ↓ Arrow Keys & Enter to Select:{RESET}"
        print(center_line(prompt_str) + "\n")

        for idx, (cmd_id, label) in enumerate(options):
            if idx == selected_index:
                print(f"{margin}{BG_ACTIVE}  ►  {label:<{max_label_w}} {RESET}")
            else:
                print(f"{margin}     {label:<{max_label_w}}")
        print()

        key = read_nav_key()

        if key == "UP":
            selected_index = (selected_index - 1) % len(options)
        elif key == "DOWN":
            selected_index = (selected_index + 1) % len(options)
        elif key in ("ENTER", "1", "2", "3", "4", "c", "u", "l", "q"):
            if key == "ENTER":
                cmd = options[selected_index][0]
            elif key in ("1", "c"):
                cmd = "check"
            elif key in ("2", "u"):
                cmd = "upgrade"
            elif key in ("3", "l"):
                cmd = "link-gen"
            elif key in ("4", "q"):
                cmd = "exit"
            else:
                cmd = "exit"

            if cmd == "check":
                run_check_cookies()
            elif cmd == "upgrade":
                run_upgrade_accounts()
            elif cmd == "link-gen":
                run_link_generator()
            elif cmd == "exit":
                clear_console()
                print()
                print(center_line(f"{GREEN_BRIGHT}[*] Goodbye! Thanks for using Spotify Multi-Tool Suite.{RESET}"))
                print()
                sys.exit(0)
        elif key == "QUIT":
            clear_console()
            sys.exit(0)


if __name__ == "__main__":
    main()
