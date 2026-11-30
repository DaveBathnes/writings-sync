# writings-sync

Automatically sync handwritten and typed notes from **Google Drive** (such as Onyx Boox exports) and **reMarkable Connect** into clean **Markdown** and **PDFs**. GitHub Actions checks for updates every 30 minutes and publishes results to your chosen storage destinations—this repository contains only processor code, never your personal notes.

```mermaid
flowchart LR
    GD["Google Drive / Boox<br/>(PDFs)"] --> Sync["1. Sync"]
    RM["reMarkable Connect<br/>(.rmdoc)"] --> Sync
    Sync --> Render["2. Render<br/>(Remarks PDF & Typed Text)"]
    Render --> Transcribe["3. Transcribe<br/>(Gemini Markdown)"]
    Transcribe --> GH["Private GitHub Repo<br/>(Primary Checkpoint)"]
    Transcribe --> Cloud["Google Drive / OneDrive<br/>(rclone Mirror)"]
```

## Features

- **Incremental end-to-end:** Only new or modified source files are downloaded, unpacked, rendered, and sent to Gemini.
- **Native + handwritten Markdown:** Typed-only reMarkable notebooks convert directly to clean Markdown without redundant PDFs; mixed and handwritten pages pair faithful Gemini transcriptions with embedded page images.
- **Multi-tablet deduplication:** Automatically picks the newest note across per-device Boox folders and deduplicates moved or renamed reMarkable notes by document UUID.
- **Resilient checkpointing:** Commits raw sources, rendered PDFs, and page-by-page Gemini progress to a private GitHub archive so interrupted runs resume without redoing work.

---

## Quick Start

### Prerequisites

- **Python 3.10+** ([download](https://www.python.org/downloads/))
- **GitHub CLI (`gh`)** ([install](https://cli.github.com/)) — Windows: `winget install --id GitHub.cli --exact`
- **`rclone`** *(only if publishing to Google Drive or OneDrive)* ([install](https://rclone.org/install/)) — Windows: `winget install --id Rclone.Rclone --exact`

### Setup in 4 Steps

1. **Fork & clone:** Fork this repository, enable **GitHub Actions** in your fork, and clone it locally.
2. **Run the setup wizard:**
   ```powershell
   # Windows
   py scripts/configure_secrets.py

   # macOS / Linux
   python3 scripts/configure_secrets.py
   ```
3. **Select sources & outputs:** Follow the prompts to connect Google Drive and/or reMarkable, enter a Gemini API key, and configure at least one destination (a **private GitHub repository** is recommended as the primary output). Review the summary and type `APPLY`.
4. **Start the first sync:** In your fork on GitHub, open **Actions → writings-sync → Run workflow**. Scheduled runs execute every 30 minutes thereafter.

> [!TIP]
> Need to update just one setting later (such as your Drive source URL or OAuth output token) or pass an existing `rclone.conf`? See the [Setup Guide](docs/setup.md#updating-existing-credentials).

---

## Output Folder Layout

Managed folders are written to the root of your private GitHub archive repository and/or inside your configured Google Drive / OneDrive output folder:

| Folder | Contents | Deletion Policy |
| :--- | :--- | :--- |
| `Raw/reMarkable/` | Incremental `.rmdoc` archive from reMarkable Connect | Non-deleting archive |
| `GoogleDrive/` *(or `Boox/`)* | Latest deduplicated PDFs synced from Google Drive | Mirrors source moves/removals in GitHub; copy-only in cloud |
| `reMarkable/` | Rendered PDFs preserving your reMarkable folder tree | Deduplicated by document UUID; omits typed-only notes |
| `Markdown/` | Generated `.md` notes and `assets/` page images | Mirrors active notes in GitHub; copy-only in cloud |

---

## Documentation

- **[Setup Guide](docs/setup.md)** — Detailed walkthrough for Google Drive service accounts, reMarkable pairing, private GitHub archives, OAuth vs. Shared Drives, and targeted secret updates.
- **[Configuration Reference](docs/configuration.md)** — All GitHub Actions secrets, repository variables, reMarkable hardware profiles (`Paper Pro`, `Paper Pro Move`, `Paper Pure`), and Gemini rate-limit settings.
- **[Architecture & Troubleshooting](docs/architecture.md)** — Pipeline stages, incremental caching/checkpointing internals, module map, and common error fixes.

---

## Local Checks

Install dependencies and run the unit test suite (no live cloud or paid Gemini calls are made):

```bash
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
```

## License

MIT. See [LICENSE](LICENSE).
