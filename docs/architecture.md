# Architecture & Troubleshooting

## Pipeline Stages

`.github/workflows/sync.yml` runs `scripts/run_pipeline.py` through five sequential phases:

1. **`validate`** — Verifies secret/variable pairings and writes workflow flags (`REMARKABLE_ENABLED`, `GOOGLE_DRIVE_ENABLED`, `RCLONE_CONFIGURED`, `GITHUB_OUTPUT_CONFIGURED`) to `$GITHUB_ENV` without exposing secret values.
2. **`sync`** — Restores managed archive folders from the private GitHub repository first (using cloud storage only to bootstrap missing folders). Runs incremental `rmapi -ni mget -i` for reMarkable and batched folder queries for Google Drive PDFs. If new source files arrived, checkpoints `Raw/`, `GoogleDrive/`, and `Markdown/` immediately.
3. **`render`** — Deduplicates `Raw/reMarkable/*.rmdoc` by internal document UUID (`lastModified` + newly added archive tie-breaking) and compares SHA-256 digests against `Markdown/.remarkable-render-state.json`. Unpacks **only** changed documents directly into isolated Xochitl folders and renders them inside a **single** cached Remarks Docker container. Typed-only notebooks bypass PDF rendering and emit structured Markdown directly. Checkpoints `reMarkable/` and `Markdown/` before Gemini runs.
4. **`transcribe`** — Rasterizes changed PDF pages to 144 DPI JPEGs and sends uncached pages to Gemini (up to `GEMINI_PAGES_PER_BATCH` pages per request) with model-tier fallback (`gemini-4-carbon` → `gemini-4-hydrogen` → `gemini-4-neon`) and automatic top-tier upgrades on later runs. Enforces runtime (`300s`), per-run (`20`), and daily (`50`) request budgets, pushes mid-run GitHub checkpoints every 5 notes, and saves page-level progress in `Markdown/.transcription-state.json`.
5. **`publish`** — Commits final updates to the private GitHub archive (reusing the runner-local checkout from `restore`) and uploads only files changed since `Markdown/.cloud-sync-state.json` via `rclone copy --files-from` (falling back to full copy on initial bootstrap or `force_publish: true`).

## Caching, Privacy & Efficiency Design

| Layer | Mechanism |
| :--- | :--- |
| **`rmapi` binary** | Cached in GitHub Actions by OS, arch, and pinned commit; Go is installed only on a cache miss. |
| **Remarks Docker image** | Built once with Nix (patching bundled RMC fontconfig) and saved as `remarks-image.tar` in Actions cache; Nix setup is skipped on cache hits. |
| **Per-document rendering** | `Markdown/.remarkable-render-state.json` tracks each UUID's archive SHA-256, device profile, and output paths so unchanged `.rmdoc` files are neither unpacked nor passed to Docker. |
| **Page-level Gemini cache** | `Markdown/.transcription-state.json` caches transcripts per page, model tier, and PDF digest so unchanged pages never incur repeat Gemini calls. |
| **Incremental cloud sync** | `Markdown/.cloud-sync-state.json` tracks the last synced GitHub commit so `rclone` uploads only newly changed non-dot files via `--files-from`. |
| **Public log privacy** | Public Actions logs obscure personal filenames/paths as `[8-hex-hash]` (including `rclone` error lines) and use `git commit --quiet` and `rclone --stats-one-line`; full paths are written only to `Markdown/.sync.log` inside your private GitHub repo. |
| **No-op runs** | When neither source has changes or pending deferred work, rendering, Gemini transcription, `rclone` installation, and publishing are skipped completely. |

## Codebase Layout

| Path | Responsibility |
| :--- | :--- |
| `scripts/run_pipeline.py` | CLI entry point for workflow phases (`validate`, `sync`, `render`, `transcribe`, `publish`, `process`). |
| `scripts/configure_secrets.py` | Interactive local setup wizard and targeted secret repair commands. |
| `scripts/common.py` | Portable filename sanitization, streaming SHA-256 hashing, path obscuring, private `.sync.log`, and atomic JSON helpers. |
| `scripts/sync_google_drive.py` | Multi-device PDF deduplication, manifest tracking (`.google-drive-sync.json`), and stale-file pruning. |
| `scripts/prepare_remarkable.py` | Safe `.rmdoc` extraction, UUID deduplication across moved/renamed archives, and isolated staging. |
| `scripts/remarks_renderer.py` | Container-side runner adding hardware profiles, native typed-text extraction, and `--batch` execution. |
| `scripts/publish_remarkable_pdfs.py` | Copies rendered PDFs, writes typed-only Markdown notes, and persists Remarks sidecars. |
| `scripts/transcribe_pdfs.py` | MuPDF page rasterization, model-tier fallback/upgrade, cost budgets, and Markdown assembly. |
| `scripts/publish_outputs.py` | Authoritative GitHub restore/checkpointing and incremental `--files-from` cloud orchestration. |
| `scripts/integrations/google_drive.py` | Read-only Drive v3 client and batched breadth-first folder listing. |
| `scripts/integrations/remarkable.py` | `rmapi` build/auth, Remarks Nix/Docker lifecycle, and incremental render state management. |
| `scripts/integrations/gemini.py` | Multi-page batching, Mermaid/form/task-list transcription prompt, pacing, and exponential backoff retry policy. |
| `scripts/integrations/rclone.py` | Remote config validation, rate-limit retries, sanitized output, and `--files-from` / full `rclone copy`. |

## Troubleshooting

| Symptom / Log Message | Cause | Resolution |
| :--- | :--- | :--- |
| **Google Drive 404** during `sync` | `GOOGLE_DRIVE_FOLDER_ID` is a display name/bad ID, or the folder wasn't shared with the service account. | Share the folder with the service account `client_email` as **Viewer**, then run `py scripts/configure_secrets.py --update-google-drive-folder` and paste the full browser URL. |
| **`storageQuotaExceeded`** during cloud `publish` | Google Drive output remote uses a service account on a personal My Drive folder. | Switch Drive output to OAuth via `py scripts/configure_secrets.py --update-google-drive-output` (or target a Google Workspace Shared Drive). |
| **`400 ObjectHandle is Invalid`** during OneDrive setup | Non-interactive `rclone config create` picked a SharePoint/Business drive (`b!...`) on your Microsoft account. | Reuse an existing `onedrive:` remote from local `rclone.conf` or accept the interactive `rclone config` fallback to select your Personal OneDrive. |
| **`missing the rclone remote section`** | `RCLONE_CONFIG_CONTENT` was overwritten without one of your active cloud remotes. | Re-run `py scripts/configure_secrets.py`, select **all** active cloud destinations, or delete the unused `OUTPUT_*_REMOTE` secret in GitHub. |
| **Gemini HTTP `429` or `503`** | Rate limit or temporary model overload. | Automatic: falls back across `GEMINI_MODEL_TIERS`, checkpoints completed pages, and resumes/upgrades on later runs. |
| **`Unknown template name`** in render logs | Notebook uses a reMarkable background template not bundled in upstream Remarks. | Benign warning: handwriting strokes still render normally; verify whether the background grid/lines matter for that note. |
| **`Some data has not been read` / `Unknown block type`** | Newer reMarkable format metadata encountered by upstream parser in permissive mode. | Benign warning unless strokes appear missing; inspect the generated PDF/Markdown for that note. |
| **`Chrome/Chromium not found`** in render logs | Remarks selected its built-in Cairo SVG-to-PDF converter instead of headless Chrome. | Expected inside the minimal Nix container; PDF rendering completes via Cairo. |
