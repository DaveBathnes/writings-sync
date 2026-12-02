# Setup Guide

The interactive setup wizard (`scripts/configure_secrets.py`) configures GitHub Actions secrets directly on your fork via `gh secret set`. Credentials are never written to your repository checkout.

## Running the Wizard

```bash
# Standard interactive setup (Windows: use `py` instead of `python3`)
python3 scripts/configure_secrets.py

# Print setup URLs instead of launching a browser automatically
python3 scripts/configure_secrets.py --no-browser

# Reuse remotes from an existing rclone config file
python3 scripts/configure_secrets.py --rclone-config /path/to/rclone.conf
```

- **Auto-detection:** The wizard automatically checks for local Google service-account `.json` keys (in the repo folder and `Downloads`), `GEMINI_API_KEY` in your environment, and existing `rclone.conf` remotes.
- **Safe re-runs:** Existing `RMAPI_DEVICE_TOKEN` and `GEMINI_API_KEY` secrets can be reused without re-entering them; unmentioned secrets are left untouched.

## Choosing Your Note Source(s)

Choose **reMarkable**, **Onyx Boox / Google Drive**, or **both**:

| Source | What You Need | Best For |
| :--- | :--- | :--- |
| **Onyx Boox / PDF Tablets** (`g`) | A Google Cloud service-account JSON key + shared Drive folder URL/ID | Onyx Boox, Supernote, or any tablet exporting PDFs into Google Drive |
| **reMarkable** (`r`) | A one-time pairing code from `my.remarkable.com` | reMarkable 2, Paper Pro, and Paper Pro Move |

### 1. Google Drive PDFs (e.g., Onyx Boox)

Uses a **read-only Google Cloud service account** so the sync job can only view the single Drive folder you share with it.

1. If you already have a service-account JSON key, the wizard skips the Google Cloud setup tabs automatically. Otherwise, it opens the pages to create a [Google Cloud project](https://console.cloud.google.com/projectcreate), enable the [Google Drive API](https://console.cloud.google.com/apis/library/drive.googleapis.com), and download a [Service Account JSON key](https://console.cloud.google.com/iam-admin/serviceaccounts).
2. Share your notes source folder in Google Drive with the service account's `client_email` as **Viewer**.
3. Paste the **full browser URL** or **folder ID** of that Drive folder into the wizard (e.g., `https://drive.google.com/drive/folders/1AbC...`). Do not enter the folder's display name.
4. **Device-folder levels** (default `1`): Strips leading per-device subfolders (such as Boox's `Tablet A/Work/Note.pdf` and `Tablet B/Work/Note.pdf`) and keeps the most recently modified copy of each logical note. Set to `0` if PDFs sit directly in your shared folder hierarchy without device subfolders.
5. **Archive folder name** (default `GoogleDrive`): Optionally rename the output archive folder (for example, `Boox`).

### 2. reMarkable Connect

No local `rmapi` or Go installation is required.

1. On first setup, the wizard opens `https://my.remarkable.com/device/browser/connect`.
2. Copy the **one-time device code** and paste it into the hidden prompt.
3. The wizard exchanges that code for a persistent `RMAPI_DEVICE_TOKEN`. Each GitHub Actions run exchanges the device token for a fresh session token automatically.

## Configuring Gemini

1. Create an API key in [Google AI Studio](https://aistudio.google.com/apikey) (or reuse `GEMINI_API_KEY` from your environment).
2. Paste it into the wizard to set `GEMINI_API_KEY`.
3. **Free vs. Paid tier:** Consumer Google AI Pro subscriptions do not automatically cover API keys, though Pro subscribers can claim monthly Google Cloud credits in AI Studio and link billing to move the key to Paid / Tier 1.
4. Review Google's API terms before syncing confidential or sensitive notes.

## Configuring Output Destinations

Choose at least one output destination:

### Private GitHub Repository *(Recommended Primary Output)*

Using a dedicated private GitHub repository gives the pipeline fast, atomic mid-run checkpoints, keeps removed notes pruned cleanly, and enables incremental `--files-from` cloud uploads.

1. Enter `owner/repository` (e.g., `your-user/my-writings`). If it doesn't exist yet, the wizard offers to create it automatically as a private repository with an initial `README.md`.
2. Create a [Fine-grained Personal Access Token](https://github.com/settings/personal-access-tokens/new?name=writings-sync-output&description=Read%2Fwrite+access+to+writings-sync+output+repo) scoped **only** to that private archive repository with **Contents: Read and write** permission.
3. Paste the token when prompted.

### Google Drive Output

> [!IMPORTANT]
> **Use OAuth for personal My Drive folders.** Google service accounts have zero storage quota for ordinary My Drive uploads (`storageQuotaExceeded`), even if shared as Editor. Only use a service account for a **Google Workspace Shared Drive** or domain-wide delegation.

- **Guided OAuth (default):** The wizard launches browser sign-in via `rclone` and asks for a target folder path (e.g., `Writings` or `Notes/Archive`, or blank for My Drive root).

### OneDrive Output

- **Auto-detect or Guided OAuth:** If `onedrive:` is already in your local `rclone.conf`, the wizard offers to reuse it. Otherwise, it launches OneDrive browser OAuth via `rclone` (falling back to interactive `rclone config` if your account has multiple SharePoint/Business drives) and asks for a destination folder (default `Documents/Writings`).

> [!WARNING]
> Keep cloud output folders separate from your Google Drive source folder so generated PDFs are never re-ingested as inputs.

## Updating Existing Credentials

For targeted fixes, you do not need to re-run the full wizard:

| Task | Command | Secrets Updated |
| :--- | :--- | :--- |
| Fix Google Drive source folder URL | `python3 scripts/configure_secrets.py --update-google-drive-folder` | `GOOGLE_DRIVE_FOLDER_ID` |
| Re-authenticate Google Drive output (when OneDrive is not configured) | `python3 scripts/configure_secrets.py --update-google-drive-output` | `OUTPUT_GOOGLE_DRIVE_REMOTE`, `RCLONE_CONFIG_CONTENT` |

*(On Windows, replace `python3` with `py`.)*

If both Google Drive and OneDrive cloud outputs are active, run the full wizard and select both cloud destinations so the shared `RCLONE_CONFIG_CONTENT` secret retains both remotes.
