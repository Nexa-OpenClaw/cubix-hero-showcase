<p align="center">
  <img src="assets/wordmark.svg" alt="Spotify" width="320">
</p>

<p align="center">
  <b>Spotify Multi-Tool CLI</b><br>
  Check cookies, upgrade accounts to Premium Family, and generate Family invite links — all inside one <code>spotify</code> command.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.10%2B-1ED760?logo=python&logoColor=white" alt="Python">
  <img src="https://img.shields.io/badge/Platform-Linux%20%7C%20Windows-191414" alt="Platform">
  <img src="https://img.shields.io/badge/UI-ANSI%20Interactive%20TUI-1ED760" alt="ANSI TUI">
</p>

---

## ⚡ Quick Install

**Linux / macOS**
```sh
curl -fsSL https://raw.githubusercontent.com/sumitvoid/Spotify-Tools/main/install.sh | sh
```

**Start Using**
```sh
spotify
```

---

## ✨ Features & Commands

| Command | Shortcut | Scans | Description |
| :--- | :---: | :--- | :--- |
| **`/check`** | `1` / `C` | Workspace / `cookies/` *(skips `results/`)* | Checks Spotify cookie `.txt` files, verifies live sessions, detects plan type (`MANAGER`, `INVITED`, `INDIVIDUAL`, `STUDENT`), and saves outputs into `results/*.txt`. |
| **`/upgrade`** | `2` / `U` | `results/` only | Checks and upgrades eligible accounts (e.g. `results/individual.txt`) to Premium Family. |
| **`/link-gen`** | `3` / `L` | `results/` only | Extracts Family invite links, home address, free slots, upcoming payment, and billing history from `results/manager.txt` into `results/links.txt` & `results/links.json`. |
| **`/exit`** | `4` / `Q` | — | Exits cleanly. |

---

## 🚀 CLI Mode (Optional)

```sh
spotify --upgrade --dry-run
spotify --upgrade --yes
```

---

## 📁 Project Structure

```
spotify-tools/
├── scripts/
│   ├── core.py            # Shared config, session, cookie & UI helpers
│   ├── check.py           # /check — cookie checker
│   ├── upgrade.py         # /upgrade — family plan upgrader
│   ├── link_gen.py        # /link-gen — family invite link generator
│   └── spotify.py         # Main interactive launcher & CLI entrypoint
└── README.md
```
