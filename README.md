# Writings Sync

Sync handwritten and typed notes from **reMarkable** and **Onyx Boox / Google Drive** into clean **Markdown** and **PDFs**. GitHub Actions runs every 2 hours during the day (`07:17–23:17 UTC`) and saves everything to your own private storage — this repo holds only code, never your notes.

```mermaid
flowchart LR
    GD["Google Drive / Boox"] --> Sync["1. Sync"]
    RM["reMarkable Connect"] --> Sync
    Sync --> Render["2. Render"]
    Render --> Transcribe["3. Transcribe (Gemini)"]
    Transcribe --> GH["Private GitHub Repo"]
    Transcribe --> Cloud["Google Drive / OneDrive"]
```

## Options

| Pick | Choices | What each does |
| :--- | :--- | :--- |
| **Sources** | **reMarkable** · **Google Drive (Boox / PDFs)** · **Both** | reMarkable pairs with a one-time code and turns typed-only notes straight into Markdown. Google Drive uses a read-only service account and keeps the newest copy across devices. |
| **Outputs** | **Private GitHub Repo** *(recommended)* · **Google Drive** · **OneDrive** | A private GitHub repo saves mid-run checkpoints and lets cloud uploads send only changed files. |

## Quick Start

Install **Python 3.10+**, **GitHub CLI (`gh`)**, and **`rclone`** (only needed for Google Drive or OneDrive output).

1. **Fork & clone** this repo, then enable **GitHub Actions** in your fork.
2. **Run the setup wizard:**
   ```powershell
   py scripts/configure_secrets.py        # Windows
   python3 scripts/configure_secrets.py   # macOS / Linux
   ```
3. **Follow the prompts** to link your tablet(s), Gemini API key, and output destination(s).
4. **Run the first sync** under **Actions → sync → Run workflow**.

## Output Folders

| Folder | Contents |
| :--- | :--- |
| `Raw/reMarkable/` | Unmodified `.rmdoc` backups from reMarkable Connect |
| `GoogleDrive/` *(or `Boox/`)* | Latest deduplicated PDFs from Google Drive |
| `reMarkable/` | Rendered reMarkable PDFs (skips typed-only notes) |
| `Markdown/` | Clean `.md` notes and `assets/` page images |

## Docs & Tests

- **[Setup Guide](docs/setup.md)** · **[Configuration](docs/configuration.md)** · **[Architecture & Troubleshooting](docs/architecture.md)**
- Local tests: `python -m pip install -r requirements.txt && python -m unittest discover -s tests -v`
- License: [MIT](LICENSE)
