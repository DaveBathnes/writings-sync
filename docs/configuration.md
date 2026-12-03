# Configuration

Set these under **Settings → Secrets and variables → Actions** on your fork.

## Secrets

| Secret | Needed for | What it is |
| :--- | :--- | :--- |
| `GOOGLE_DRIVE_SERVICE_ACCOUNT_JSON` | Drive source | Read-only service account JSON key |
| `GOOGLE_DRIVE_FOLDER_ID` | Drive source | Source folder ID from its Drive URL |
| `GOOGLE_DRIVE_DEVICE_FOLDER_LEVELS` | Drive source *(optional)* | Device subfolders to strip when deduplicating (default `1`) |
| `GOOGLE_DRIVE_OUTPUT_DIR` | Drive source *(optional)* | Output folder name (default `GoogleDrive`, e.g. `Boox`) |
| `RMAPI_DEVICE_TOKEN` | reMarkable | Device token from the setup wizard |
| `RMAPI_CONFIG_YAML` | reMarkable *(alt)* | Full `rmapi` YAML config (short-lived `usertoken` is stripped automatically) |
| `GEMINI_API_KEY` | Transcription | Google AI Studio API key |
| `GEMINI_MODEL` | Transcription *(optional)* | Override primary Gemini model (default `gemini-4-carbon`) |
| `OUTPUT_GITHUB_REPOSITORY` | GitHub output | Private archive repo (`owner/repository`) |
| `OUTPUT_GITHUB_TOKEN` | GitHub output | Fine-grained PAT with `Contents: Read and write` on that repo |
| `OUTPUT_GOOGLE_DRIVE_REMOTE` | Drive output | rclone path, e.g. `writings-sync-output:Writings` |
| `OUTPUT_ONEDRIVE_REMOTE` | OneDrive output | rclone path, e.g. `onedrive:Documents/Writings` |
| `RCLONE_CONFIG_CONTENT` | Cloud output | rclone config holding all enabled cloud remotes |

## Variables (optional)

| Variable | Default | What it controls |
| :--- | :--- | :--- |
| `REMARKABLE_DEFAULT_DEVICE` | `Paper Pro` | Page size for blank reMarkable pages (`Paper Pro`, `Paper Pro Move`, `Paper Pure`) |
| `REMARKABLE_DEVICE_MAP` | *(unset)* | JSON map of document UUID → profile for mixed devices |
| `GEMINI_MIN_REQUEST_INTERVAL_SECONDS` | `12` | Seconds between Gemini requests (`2`–`3` works well on Paid tier) |
| `GEMINI_PAGES_PER_BATCH` | `5` | Max PDF pages sent in one Gemini request |
| `GEMINI_MAX_RUNTIME_SECONDS` | `300` | Soft time limit (seconds) for Gemini per run so work is always saved |
| `GEMINI_MAX_REQUESTS_PER_RUN` | `20` | Max Gemini requests per run (`0` disables) |
| `GEMINI_MAX_REQUESTS_PER_DAY` | `50` | Max Gemini requests per UTC day (`0` disables) |
| `GEMINI_CHECKPOINT_NOTES` | `5` | Push `Markdown/` to GitHub every N completed notes (`0` disables) |

## reMarkable page sizes

Pages with an imported PDF always keep that PDF's size. Blank notebook pages use `REMARKABLE_DEFAULT_DEVICE` (or `REMARKABLE_DEVICE_MAP` per UUID):

| Profile | Aliases | Size (px) | DPI |
| :--- | :--- | :--- | :--- |
| `Paper Pro` | `RMPP`, `PAPER_PRO` | 1620 × 2160 | 229 |
| `Paper Pro Move` | `RMPPM`, `MOVE`, `PAPER_PRO_MOVE` | 954 × 1696 | 264 |
| `Paper Pure` | `RMPPURE`, `PURE`, `RM2`, `PAPER_PURE` | 1404 × 1872 | 226 |

To override one notebook, get its UUID from `Raw/reMarkable/<note>.rmdoc` (`<uuid>.metadata`) and set `REMARKABLE_DEVICE_MAP`:

```json
{
  "3f2c1a90-1234-4abc-9def-0123456789ab": "Paper Pro Move"
}
```

## Gemini retries & budgets

- **Retries:** Transient errors (`408`, `429`, `5xx`, timeouts) retry up to 5 times (`10s`, `20s`, `40s`, `80s`, max `120s`).
- **Model fallback & upgrades:** On quota or outage, transcription steps down through `gemini-4-carbon` → `gemini-4-hydrogen` → `gemini-4-neon`, saves the note, and upgrades it back to `gemini-4-carbon` on a later run.
- **Budget deferral:** When a time, per-run, or daily cap is hit, completed pages and notes are saved and the rest wait for the next run.
