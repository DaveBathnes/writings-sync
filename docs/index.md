# Writings Sync

Automatically turn handwritten and typed notes from **reMarkable** and **Onyx Boox (via Google Drive)** into clean, searchable **Markdown** and **PDFs** using GitHub Actions and Gemini.

Your notes and credentials stay yours: this repository holds only the processor code, while your notes are synced to your own **private GitHub repository**, **Google Drive**, and/or **OneDrive**.

## Choose Your Setup

### 1. Pick Your Note Source(s)

| Tablet / Source | How It Works | Best For |
| :--- | :--- | :--- |
| **reMarkable** (`RMAPI_DEVICE_TOKEN`) | Syncs `.rmdoc` notebooks from reMarkable Connect, renders handwritten strokes via Remarks, and converts typed-only pages directly to Markdown. | reMarkable 2, Paper Pro, Paper Pro Move |
| **Onyx Boox / PDF Tablets** (`GOOGLE_DRIVE_FOLDER_ID`) | Watches a shared Google Drive folder (read-only service account) and deduplicates copies across devices. | Onyx Boox, Supernote, or any tablet exporting PDFs to Drive |
| **Both** | Syncs both sources and interleaves transcription fairly across them. | Mixed tablet setups |

### 2. Pick Your Destination(s)

| Destination | Role | Notes |
| :--- | :--- | :--- |
| **Private GitHub Repo** *(Recommended)* | Primary archive & incremental checkpoint | Keeps full version history, enables fast `--files-from` cloud syncs, and stores private `.sync.log` and state files. |
| **Google Drive** | Cloud mirror | Guided browser OAuth setup via `rclone`. |
| **OneDrive** | Cloud mirror | Guided browser OAuth (or reuses an existing `rclone.conf`). |

## Documentation

- **[Setup Guide](setup.md)** — Step-by-step fork & wizard walkthrough (`py scripts/configure_secrets.py`).
- **[Configuration Reference](configuration.md)** — All secrets, optional tuning variables, device profiles, and Gemini cost/rate-limit controls.
- **[Architecture & Troubleshooting](architecture.md)** — Pipeline stages, caching, privacy design, and common fixes.
