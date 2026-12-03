# Architecture & Troubleshooting

## How a Sync Run Works

`.github/workflows/sync.yml` runs `scripts/run_pipeline.py` in five steps:

1. **`validate`** — Checks which sources and outputs are set without printing secret values.
2. **`sync`** — Restores existing outputs from your private GitHub repo, downloads only new/changed `.rmdoc` and Drive PDF files, and checkpoints raw updates.
3. **`render`** — Deduplicates reMarkable notebooks by UUID, renders only changed `.rmdoc` files in a cached Remarks Docker container, and writes Markdown directly for typed-only notes.
4. **`transcribe`** — Turns changed PDF pages into 144 DPI JPEGs and sends uncached pages to Gemini within your time/request budgets, checkpointing to GitHub every 5 notes.
5. **`publish`** — Pushes final updates to your private GitHub repo, then uploads only files changed since `Markdown/.cloud-sync-state.json` via `rclone copy --files-from` (or full folders on first run / `force_publish: true`).

## Caching & Privacy

| Area | How it works |
| :--- | :--- |
| **Tools** | `rmapi` and the Remarks Docker image are cached (`Go` and `Nix` skip on cache hits). |
| **Rendering & Gemini** | `Markdown/.remarkable-render-state.json` and `Markdown/.transcription-state.json` track hashes and completed pages so unchanged work is never repeated. |
| **Cloud uploads** | `Markdown/.cloud-sync-state.json` tracks the last synced GitHub commit so `rclone` uploads only changed files. |
| **Public logs** | Public Actions logs hide personal filenames as `[hash]` (including `rclone` errors). Full paths are logged only to `Markdown/.sync.log` in your private GitHub repo. |
| **No-op runs** | If nothing changed and no work is pending, rendering, Gemini, `rclone`, and publishing all skip. |

## Scripts

| File | What it does |
| :--- | :--- |
| `scripts/run_pipeline.py` | Runs `validate`, `sync`, `render`, `transcribe`, and `publish` |
| `scripts/configure_secrets.py` | Interactive local setup wizard |
| `scripts/common.py` | Safe filenames, SHA-256 hashing, `[hash]` log hiding, and private `.sync.log` |
| `scripts/sync_google_drive.py` | Deduplicates and syncs Google Drive PDFs |
| `scripts/prepare_remarkable.py` | Unpacks `.rmdoc` files and deduplicates by UUID |
| `scripts/remarks_renderer.py` | Runs Remarks in Docker with device profiles and typed-text extraction |
| `scripts/publish_remarkable_pdfs.py` | Saves rendered PDFs and typed-only Markdown notes |
| `scripts/transcribe_pdfs.py` | Rasterizes PDFs, manages Gemini budgets/fallbacks, and builds Markdown |
| `scripts/publish_outputs.py` | Restores/pushes the private GitHub archive and runs incremental cloud syncs |
| `scripts/integrations/` | API/CLI wrappers for Google Drive, reMarkable/Remarks, Gemini, and `rclone` |

## Troubleshooting

| Problem | Cause | Fix |
| :--- | :--- | :--- |
| **Google Drive 404** in `sync` | Bad folder ID, or folder not shared with the service account | Share the folder with the service account `client_email` as **Viewer**, then run `py scripts/configure_secrets.py --update-google-drive-folder`. |
| **`storageQuotaExceeded`** in `publish` | Drive output uses a service account on personal My Drive | Switch Drive output to OAuth with `py scripts/configure_secrets.py --update-google-drive-output` (or use a Shared Drive). |
| **`400 ObjectHandle is Invalid`** on OneDrive setup | Auto-OAuth picked a SharePoint/Business drive | Reuse `onedrive:` from local `rclone.conf` or use the interactive `rclone config` fallback to pick Personal OneDrive. |
| **`missing the rclone remote section`** | `RCLONE_CONFIG_CONTENT` dropped an active remote | Re-run `py scripts/configure_secrets.py` and select all active cloud outputs. |
| **Gemini `429` or `503`** | Rate limit or temporary outage | Handled automatically via retries, model-tier fallback, and deferral to the next run. |
| **Benign render warnings** | `Unknown template name`, `Unknown block type`, or `Chrome/Chromium not found` | Normal inside the minimal Remarks container; Cairo renders the PDFs fine. |
