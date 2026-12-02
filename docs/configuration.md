# Configuration Reference

Set secrets and variables under **Settings → Secrets and variables → Actions** on your fork.

## Secrets

| Secret | Used for | Description |
| :--- | :--- | :--- |
| `GOOGLE_DRIVE_SERVICE_ACCOUNT_JSON` | Drive source | Read-only service account JSON key |
| `GOOGLE_DRIVE_FOLDER_ID` | Drive source | Source folder ID from its Drive URL |
| `GOOGLE_DRIVE_DEVICE_FOLDER_LEVELS` | Drive source *(optional)* | Leading device folders to ignore when deduplicating (default `1`) |
| `GOOGLE_DRIVE_OUTPUT_DIR` | Drive source *(optional)* | Output folder name (default `GoogleDrive`, e.g. `Boox`) |
| `RMAPI_DEVICE_TOKEN` | reMarkable | Device token created by the setup wizard |
| `RMAPI_CONFIG_YAML` | reMarkable *(alt)* | Full `rmapi` YAML config (short-lived `usertoken` is stripped automatically) |
| `GEMINI_API_KEY` | Transcription | Google AI Studio API key |
| `GEMINI_MODEL` | Transcription *(optional)* | Override primary Gemini model (default `gemini-4-carbon`) |
| `OUTPUT_GITHUB_REPOSITORY` | GitHub output | Private archive repo (`owner/repository`) |
| `OUTPUT_GITHUB_TOKEN` | GitHub output | Fine-grained PAT with `Contents: Read and write` on that repo |
| `OUTPUT_GOOGLE_DRIVE_REMOTE` | Drive output | rclone destination, e.g. `writings-sync-output:Writings` |
| `OUTPUT_ONEDRIVE_REMOTE` | OneDrive output | rclone destination, e.g. `onedrive:Documents/Writings` |
| `RCLONE_CONFIG_CONTENT` | Cloud output | rclone config containing all enabled cloud remotes |

## Variables (Optional Tuning)

| Variable | Default | Description |
| :--- | :--- | :--- |
| `REMARKABLE_DEFAULT_DEVICE` | `Paper Pro` | Page size for blank reMarkable pages (`Paper Pro`, `Paper Pro Move`, or `Paper Pure`) |
| `REMARKABLE_DEVICE_MAP` | *(unset)* | JSON map of document UUID → profile for mixed-device accounts |
| `GEMINI_MIN_REQUEST_INTERVAL_SECONDS` | `12` | Minimum seconds between Gemini requests (`2`–`3` works well on Paid tier) |
| `GEMINI_PAGES_PER_BATCH` | `5` | Max PDF pages sent per Gemini request |
| `GEMINI_MAX_RUNTIME_SECONDS` | `300` | Soft time limit (seconds) for Gemini per run so work is always published |
| `GEMINI_MAX_REQUESTS_PER_RUN` | `20` | Max Gemini API requests per run (`0` disables) |
| `GEMINI_MAX_REQUESTS_PER_DAY` | `50` | Max Gemini API requests per UTC day across all runs (`0` disables) |
| `GEMINI_CHECKPOINT_NOTES` | `5` | Push `Markdown/` checkpoints to GitHub every N completed notes (`0` disables) |

## reMarkable Device Profiles

Pages backed by an imported PDF always use that PDF's size. Blank notebook pages use `REMARKABLE_DEFAULT_DEVICE` (or `REMARKABLE_DEVICE_MAP` per UUID):

| Profile | Aliases | Size (px) | DPI |
| :--- | :--- | :--- | :--- |
| `Paper Pro` | `RMPP`, `PAPER_PRO` | 1620 × 2160 | 229 |
| `Paper Pro Move` | `RMPPM`, `MOVE`, `PAPER_PRO_MOVE` | 954 × 1696 | 264 |
| `Paper Pure` | `RMPPURE`, `PURE`, `RM2`, `PAPER_PURE` | 1404 × 1872 | 226 |

To override one notebook, find its UUID in `Raw/reMarkable/<note>.rmdoc` (`<uuid>.metadata`) and set `REMARKABLE_DEVICE_MAP`:

```json
{
  "3f2c1a90-1234-4abc-9def-0123456789ab": "Paper Pro Move"
}
```

## Gemini Retries & Model Tiers

- **Retries:** Transient errors (`408`, `429`, `5xx`, timeouts) retry up to 5 times (`10s`, `20s`, `40s`, `80s`, capped at `120s`).
- **Fallback & upgrade:** If a model hits quota or an outage, transcription falls back through `gemini-4-carbon` → `gemini-4-hydrogen` → `gemini-4-neon`, saves the note, and automatically upgrades it back to `gemini-4-carbon` on a later run.
- **Budget deferral:** When a run hits the time, per-run, or daily request limit, completed pages and notes are saved and the rest wait for the next run.
