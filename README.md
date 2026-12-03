# Writings Sync

Sync handwritten and typed notes from **reMarkable** and **Onyx Boox / Google Drive** into clean **Markdown** and **PDFs**. GitHub Actions runs every 2 hours during the day (`07:17–23:17 UTC`) and saves outputs to your own private storage — this repo holds only code, never your notes.

```mermaid
flowchart LR
    GD["Google Drive / Boox"] --> Sync["1. Sync"]
    RM["reMarkable Connect"] --> Sync
    Sync --> Render["2. Render"]
    Render --> Transcribe["3. Transcribe (Gemini)"]
    Transcribe --> GH["Private GitHub Repo"]
    Transcribe --> Cloud["Google Drive / OneDrive"]
```

## Getting Started

Pick either tablet source (or both) and at least one destination during setup:

| Pick | Options | What each does |
| :--- | :--- | :--- |
| **Sources** | **reMarkable** · **Google Drive (Boox / PDFs)** · **Both** | reMarkable pairs with a one-time code and converts typed-only notes straight to Markdown. Google Drive uses a read-only service account and keeps the newest copy across devices. |
| **Outputs** | **Private GitHub Repo** *(recommended)* · **Google Drive** · **OneDrive** | A private GitHub repo saves mid-run checkpoints and lets cloud uploads send only changed files. |

### Prerequisites

- **Python 3.10+** ([download](https://www.python.org/downloads/))
- **GitHub CLI (`gh`)** ([install](https://cli.github.com/)) — Windows: `winget install --id GitHub.cli --exact`
- **`rclone`** *(only needed for Google Drive or OneDrive output)* ([install](https://rclone.org/install/)) — Windows: `winget install --id Rclone.Rclone --exact`

### Installing

1. **Fork & clone** this repo, then enable **GitHub Actions** in your fork.
2. **Run the setup wizard:**
   ```powershell
   py scripts/configure_secrets.py        # Windows
   python3 scripts/configure_secrets.py   # macOS / Linux
   ```
3. **Follow the prompts** to connect your tablet source(s), Gemini API key, and output destination(s).
4. **Run the first sync** under **Actions → sync → Run workflow**.

See the [Setup Guide](docs/setup.md) and [Configuration Reference](docs/configuration.md) for all options and tuning variables.

## Running the tests

Run the unit test suite locally (no live cloud or paid Gemini calls are made):

```bash
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
```

## Deployment

- **Automated syncs:** [.github/workflows/sync.yml](.github/workflows/sync.yml) runs on GitHub Actions (`07:17–23:17 UTC` every 2 hours) and writes outputs to:
  - `Raw/reMarkable/` — unmodified `.rmdoc` backups from reMarkable Connect
  - `GoogleDrive/` *(or `Boox/`)* — latest deduplicated PDFs from Google Drive
  - `reMarkable/` — rendered reMarkable PDFs (skips typed-only notes)
  - `Markdown/` — clean `.md` notes and `assets/` page images
- **Documentation site:** [.github/workflows/pages.yml](.github/workflows/pages.yml) publishes [`docs/`](docs/index.md) to GitHub Pages.
- **Details:** See [Architecture & Troubleshooting](docs/architecture.md) for caching, privacy, and error fixes.

## Built With

- [Google Gemini](https://ai.google.dev/) — Handwriting, diagram, and form transcription
- [Remarks](https://github.com/lucasrla/remarks) — reMarkable `.rmdoc` rendering and typed-text extraction
- [rmapi](https://github.com/ddvk/rmapi) — reMarkable Connect sync
- [rclone](https://rclone.org/) — Incremental Google Drive and OneDrive uploads

## Contributing

Issues and pull requests are welcome. Please run `python -m unittest discover -s tests` before opening a pull request.

## License

This project is licensed under the MIT License — see [LICENSE](LICENSE) for details.
