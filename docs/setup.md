# Setup guide

The setup wizard (`scripts/configure_secrets.py`) saves your credentials straight to GitHub Actions Secrets via `gh`. Nothing is saved in your local repo.

```bash
python3 scripts/configure_secrets.py                              # Standard setup (use `py` on Windows)
python3 scripts/configure_secrets.py --no-browser                 # Print links instead of opening browser tabs
python3 scripts/configure_secrets.py --rclone-config path/to.conf # Use an existing rclone config file
```

The wizard automatically checks for local Google service-account `.json` keys (in this folder and `Downloads`), `GEMINI_API_KEY` in your environment, and existing `rclone.conf` remotes. Existing `RMAPI_DEVICE_TOKEN` and `GEMINI_API_KEY` secrets can be reused on re-runs.

## 1. Sources

### Onyx Boox / PDF tablets (Google Drive)

Uses a **read-only** Google Cloud service account so the job can only view the folder you share with it.

1. If you already have a service-account `.json` key, the wizard skips the Google Cloud setup pages. Otherwise it opens them so you can create a project, enable the Google Drive API, and download a key.
2. Share your Drive notes folder with the service account's `client_email` as **Viewer**.
3. Paste the folder's **browser URL** or **folder ID** into the wizard (not its display name).
4. **Device-folder levels** (default `1`): Strips top-level device folders (like `Tablet A/Work/Note.pdf` and `Tablet B/Work/Note.pdf`) and keeps the newest copy. Set to `0` if you don't use device subfolders.
5. **Archive folder name** (default `GoogleDrive`): Rename if you like (for example, `Boox`).

### reMarkable Connect

1. The wizard opens `https://my.remarkable.com/device/browser/connect`.
2. Paste the one-time code; the wizard swaps it for a long-lived `RMAPI_DEVICE_TOKEN`.

## 2. Gemini

1. Create an API key in [Google AI Studio](https://aistudio.google.com/apikey) and paste it in.
2. **Tip:** Consumer Google AI Pro plans don't cover API keys by default, but Pro users can claim monthly Cloud credits in AI Studio and link billing to move to the Paid tier.

## 3. Output destinations

### Private GitHub repository *(recommended)*

1. Enter `owner/repository` (e.g., `your-name/my-writings`). If it doesn't exist, the wizard can create it as a private repo for you.
2. Create a [Fine-grained Personal Access Token](https://github.com/settings/personal-access-tokens/new?name=writings-sync-output&description=Read%2Fwrite+access+to+writings-sync+output+repo) with **Contents: Read and write** on just that repo.

### Google Drive output

> [!IMPORTANT]
> Use **OAuth** for personal My Drive folders. Service accounts have no upload quota on personal My Drive (`storageQuotaExceeded`).

The wizard opens Google sign-in in your browser and asks which folder should receive the files.

### OneDrive output

If `onedrive:` is already in your local `rclone.conf`, the wizard offers to reuse it. Otherwise it opens Microsoft sign-in (with an interactive `rclone config` fallback if needed) and asks for a folder (default `Documents/Writings`).

> [!WARNING]
> Keep output folders separate from your Google Drive source folder so generated PDFs aren't synced back as inputs.

## Changing one setting later

| Change | Command |
| :--- | :--- |
| Google Drive source folder | `python3 scripts/configure_secrets.py --update-google-drive-folder` |
| Google Drive output OAuth *(without OneDrive)* | `python3 scripts/configure_secrets.py --update-google-drive-output` |

*(Use `py` on Windows. If both Google Drive and OneDrive are enabled, re-run the full wizard and pick both so both stay in `RCLONE_CONFIG_CONTENT`.)*
