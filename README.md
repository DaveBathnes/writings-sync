# Writings Sync

Automatically sync handwritten and typed notes from **reMarkable** and **Onyx Boox / Google Drive** into clean **Markdown** and **PDFs**. GitHub Actions runs on a daytime hourly schedule (`07:17–23:17 UTC`) and publishes results to your chosen storage destinations — this public repository contains only processor code, never your personal notes.

```mermaid
flowchart LR
    GD["Google Drive / Boox<br/>(PDFs)"] --> Sync["1. Sync"]
    RM["reMarkable Connect<br/>(.rmdoc)"] --> Sync
    Sync --> Render["2. Render<br/>(Remarks PDF & Typed Text)"]
    Render --> Transcribe["3. Transcribe<br/>(Gemini Markdown)"]
    Transcribe --> GH["Private GitHub Repo<br/>(Primary Checkpoint)"]
    Transcribe --> Cloud["Google Drive / OneDrive<br/>(Incremental rclone Mirror)"]
```

## Choose Your Setup

Pick either tablet source (or both) and at least one destination:

| Choice | Options | Notes |
| :--- | :--- | :--- |
| **Note Sources** | **reMarkable** *(Connect cloud)* · **Google Drive** *(Onyx Boox / PDFs)* · **Both** | Boox/Drive syncs exported PDFs via a read-only service account; reMarkable pairs once with a device code and converts typed-only notes directly to Markdown. |
| **Destinations** | **Private GitHub Repo** *(recommended)* · **Google Drive** · **OneDrive** | A private GitHub repo gives atomic mid-run checkpoints and enables fast `--files-from` cloud uploads. |

## Features

- **Incremental end-to-end:** Only new or changed source files are downloaded, unpacked, rendered, transcribed, and uploaded to cloud storage (`--files-from`).
- **Native + handwritten Markdown:** Typed-only reMarkable notebooks convert directly to clean Markdown without redundant PDFs; mixed and handwritten pages pair Gemini transcriptions with Mermaid diagrams, task lists, and clean headings.
- **Cost & privacy guardrails:** Enforces per-run (`20` requests / `5m`) and daily (`50` requests/day) Gemini budgets with model-tier fallback and automatic top-tier upgrades. Public Actions logs obscure personal filenames as `[hash]`, while full paths go only to `Markdown/.sync.log` in your private archive.
- **Multi-tablet deduplication:** Picks the newest copy across per-device Boox folders and deduplicates moved or renamed reMarkable notes by document UUID.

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
3. **Follow the prompts:** Pick your sources (`reMarkable` and/or `Google Drive / Boox`), enter a Gemini API key, and choose your output destinations (the wizard auto-detects local service-account keys, `rclone.conf` remotes, and creates your private GitHub archive repo if needed).
4. **Start the first sync:** In your fork on GitHub, open **Actions → sync → Run workflow** (leave `force_publish` unchecked for normal incremental runs). Scheduled runs execute hourly from `07:17` to `23:17 UTC`.

> [!TIP]
> Need to update just one setting later (such as your Drive source URL or OAuth output token) or pass an existing `rclone.conf`? See the [Setup Guide](docs/setup.md#updating-existing-credentials).

## Output Folder Layout

Managed folders are written to the root of your private GitHub archive repository and/or inside your configured Google Drive / OneDrive output folder:

| Folder | Contents | Deletion Policy |
| :--- | :--- | :--- |
| `Raw/reMarkable/` | Incremental `.rmdoc` archive from reMarkable Connect | Non-deleting archive |
| `GoogleDrive/` *(or `Boox/`)* | Latest deduplicated PDFs synced from Google Drive | Mirrors source moves/removals in GitHub; copy-only in cloud |
| `reMarkable/` | Rendered PDFs preserving your reMarkable folder tree | Deduplicated by document UUID; omits typed-only notes |
| `Markdown/` | Generated `.md` notes and `assets/` page images *(plus private dot-files in GitHub only)* | Mirrors active notes in GitHub; copy-only in cloud |

## Documentation

Browse the full docs in [`docs/`](docs/index.md) (also published via GitHub Pages when enabled on your fork):

- **[Setup Guide](docs/setup.md)** — Walkthrough for reMarkable vs. Boox/Google Drive, private GitHub archives, guided OAuth, and targeted secret updates.
- **[Configuration Reference](docs/configuration.md)** — All GitHub Actions secrets, optional tuning variables, reMarkable hardware profiles (`Paper Pro`, `Paper Pro Move`, `Paper Pure`), and Gemini budget/retry policy.
- **[Architecture & Troubleshooting](docs/architecture.md)** — Pipeline stages, incremental caching/checkpointing internals, privacy design, and common error fixes.

## Local Checks

Install dependencies and run the unit test suite (no live cloud or paid Gemini calls are made):

```bash
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
```

## License

MIT. See [LICENSE](LICENSE).
