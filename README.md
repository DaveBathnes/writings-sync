# Writings Sync

Sync handwritten and typed notes from **reMarkable** and **Onyx Boox / Google Drive** into clean **Markdown** and **PDFs**. GitHub Actions checks for changes every hour during the day (`07:17–23:17 UTC`) and saves outputs to your own private storage — this repo holds only code, never your notes.

```mermaid
flowchart LR
    GD["Google Drive / Boox"] --> Sync["1. Sync"]
    RM["reMarkable Connect"] --> Sync
    Sync --> Render["2. Render"]
    Render --> Transcribe["3. Transcribe (Gemini)"]
    Transcribe --> GH["Private GitHub Repo"]
    Transcribe --> Cloud["Google Drive / OneDrive"]
```

## Pick Your Options

| Step | Options | How it works |
| :--- | :--- | :--- |
| **Source(s)** | **reMarkable** · **Google Drive (Boox / PDFs)** · **Both** | reMarkable pairs via a one-time code and converts typed-only notes directly to Markdown. Google Drive uses a read-only service account and keeps the newest copy across devices. |
| **Output(s)** | **Private GitHub Repo** *(recommended)* · **Google Drive** · **OneDrive** | A private GitHub repo gives fast mid-run checkpoints and lets cloud uploads transfer only changed files. |

## Quick Start

You'll need **Python 3.10+**, **GitHub CLI (`gh`)**, and **`rclone`** (only if syncing outputs to Google Drive or OneDrive).

1. **Fork & clone** this repository, and enable **GitHub Actions** in your fork.
2. **Run the setup wizard:**
   ```powershell
   py scripts/configure_secrets.py        # Windows
   python3 scripts/configure_secrets.py   # macOS / Linux
   ```
3. **Follow the prompts** to connect your tablet source(s), Gemini API key, and output destination(s).
4. **Run the first sync** in GitHub under **Actions → sync → Run workflow**.

## Output Folders

| Folder | What's in it |
| :--- | :--- |
| `Raw/reMarkable/` | Unmodified `.rmdoc` backups from reMarkable Connect |
| `GoogleDrive/` *(or `Boox/`)* | Latest deduplicated PDFs from Google Drive |
| `reMarkable/` | Rendered reMarkable PDFs (omits typed-only notes) |
| `Markdown/` | Clean `.md` notes and `assets/` page images |

## Documentation

- **[Setup Guide](docs/setup.md)** — Connecting reMarkable, Boox/Drive, Gemini, and outputs
- **[Configuration Reference](docs/configuration.md)** — Secrets, tuning variables, device profiles, and Gemini limits
- **[Architecture & Troubleshooting](docs/architecture.md)** — How caching, privacy, and error recovery work

## Local Tests

```bash
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
```

MIT License — see [LICENSE](LICENSE).
