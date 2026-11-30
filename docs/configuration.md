# Configuration Reference

All credentials are stored in **Settings → Secrets and variables → Actions** on your processor fork.

## GitHub Actions Secrets

| Secret | Required | Description |
| :--- | :--- | :--- |
| `GOOGLE_DRIVE_SERVICE_ACCOUNT_JSON` | For Drive source | JSON key for the read-only service account shared on the source folder. |
| `GOOGLE_DRIVE_FOLDER_ID` | For Drive source | Folder ID extracted from `https://drive.google.com/drive/folders/<ID>`. |
| `GOOGLE_DRIVE_DEVICE_FOLDER_LEVELS` | Optional | Leading folder levels ignored when deduplicating across devices (default: `1`). |
| `GOOGLE_DRIVE_OUTPUT_DIR` | Optional | Output folder name for synced Drive PDFs (default: `GoogleDrive`, e.g., `Boox`). |
| `RMAPI_DEVICE_TOKEN` | For reMarkable | Persistent reMarkable device token registered by the setup wizard. |
| `RMAPI_CONFIG_YAML` | Alternative | Full `rmapi` YAML config (any short-lived `usertoken` is stripped automatically). |
| `GEMINI_API_KEY` | For transcription | Google AI Studio API key used to transcribe new/updated PDF pages. |
| `GEMINI_MODEL` | Optional | Override the Gemini model name (default: `gemini-4-carbon`). |
| `OUTPUT_GITHUB_REPOSITORY` | If GitHub output | Private archive repo in `owner/repository` format. |
| `OUTPUT_GITHUB_TOKEN` | If GitHub output | Fine-grained PAT with `Contents: Read and write` on the archive repo. |
| `OUTPUT_GOOGLE_DRIVE_REMOTE` | If Drive output | rclone destination path, e.g., `writings-sync-output:Writings`. |
| `OUTPUT_ONEDRIVE_REMOTE` | If OneDrive output | rclone destination path, e.g., `onedrive:Documents/Writings`. |
| `RCLONE_CONFIG_CONTENT` | If cloud output | rclone configuration containing sections for all enabled cloud outputs. |

## GitHub Actions Variables

Set optional non-secret tuning values under **Settings → Secrets and variables → Actions → Variables**:

| Variable | Default | Description |
| :--- | :--- | :--- |
| `REMARKABLE_DEFAULT_DEVICE` | `Paper Pro` | Default page-dimension profile for notebook pages without an attached PDF (`Paper Pro`, `Paper Pro Move`, or `Paper Pure`). |
| `REMARKABLE_DEVICE_MAP` | *(unset)* | JSON object mapping specific document UUIDs to device profiles, e.g. `{"<uuid>": "Paper Pro Move"}`. |
| `GEMINI_MIN_REQUEST_INTERVAL_SECONDS` | `12` | Minimum delay in seconds between consecutive Gemini API requests (including retries). |
| `GEMINI_PAGES_PER_BATCH` | `5` | Maximum number of PDF pages sent per Gemini API request (falls back to single-page on delimiter mismatch). |
| `GEMINI_MAX_RUNTIME_SECONDS` | `300` | Soft time budget in seconds for the Gemini step (default 5 minutes) so completed work is saved and published well before the 25-minute job timeout. |
| `GEMINI_MAX_REQUESTS_PER_RUN` | `20` | Maximum Gemini API requests per workflow run (`0` disables) to cap per-run API spend; remaining work resumes on the next run. |
| `GEMINI_MAX_REQUESTS_PER_DAY` | `50` | Maximum Gemini API requests per UTC day across all scheduled runs (`0` disables) so 30-minute cron runs cannot burn unbounded daily spend on a large backlog. |
| `GEMINI_CHECKPOINT_NOTES` | `5` | Push intermediate `Markdown/` checkpoints to the private GitHub repo after every N completed notes (`0` disables). |

## reMarkable Device Profiles

Downloaded `.rmdoc` metadata does not reliably distinguish reMarkable hardware models for blank notebook pages (pages backed by an imported PDF always use that PDF's native dimensions). Supported profile values and aliases:

| Profile Name | Aliases | Dimensions (px) | DPI | Target Hardware |
| :--- | :--- | :--- | :--- | :--- |
| `Paper Pro` | `RMPP`, `PAPER_PRO` | 1620 × 2160 *(upstream)* | 229 | reMarkable Paper Pro |
| `Paper Pro Move` | `RMPPM`, `MOVE`, `PAPER_PRO_MOVE` | 954 × 1696 | 264 | reMarkable Paper Pro Move |
| `Paper Pure` | `RMPPURE`, `PURE`, `RM2`, `PAPER_PURE` | 1404 × 1872 | 226 | reMarkable 2 / Paper Pure |

To override individual documents in a mixed-device account, find the document UUID in `Raw/reMarkable/` (inside `<note>.rmdoc` as `<uuid>.metadata`) and set `REMARKABLE_DEVICE_MAP`:

```json
{
  "3f2c1a90-1234-4abc-9def-0123456789ab": "Paper Pro Move",
  "9a8b7c6d-5678-4fed-8cba-fedcba987654": "Paper Pure"
}
```

## Gemini Pacing & Retry Policy

- **Request pacing:** Defaults to `12` seconds between API calls (~5 RPM). Increase `GEMINI_MIN_REQUEST_INTERVAL_SECONDS` (e.g., `30` for ≤2 RPM) if your Google AI Studio tier has stricter per-minute limits.
- **Bounded retries:** Transient errors (`408`, `429`, `5xx`, and network timeouts) retry up to **5 attempts** with exponential backoff (`10s`, `20s`, `40s`, `80s`), honoring longer server `Retry-After` / `RetryInfo` headers up to 120 seconds per attempt.
- **Model-tier fallback & automatic upgrade:** When the primary model hits quota exhaustion, temporary outage, or unavailability, transcription automatically cycles through the quality-ordered tier (`gemini-4-carbon` → `gemini-4-hydrogen` → `gemini-4-neon`) and saves the fallback result. On subsequent runs, notes transcribed by a lower tier are automatically re-transcribed and upgraded to the target top-tier model once it is available again.
- **Long cooldown deferral:** If all fallback tiers are exhausted or unavailable, completed pages are saved immediately and remaining pages are deferred to the next scheduled workflow run.
