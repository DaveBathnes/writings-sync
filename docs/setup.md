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

- On repeat runs, the wizard offers to keep your existing `RMAPI_DEVICE_TOKEN` and `GEMINI_API_KEY` without reading their secret values.
- Unmentioned secrets are left untouched; to delete an unused secret completely, remove it in **Settings → Secrets and variables → Actions**.

---

## Configuring Sources

Choose one or both sources when prompted:

### 1. Google Drive PDFs (e.g., Onyx Boox)

Uses a **read-only Google Cloud service account** so the sync job can only view the single Drive folder you share with it.

1. Create or select a [Google Cloud project](https://console.cloud.google.com/projectcreate) and enable the [Google Drive API](https://console.cloud.google.com/apis/library/drive.googleapis.com).
2. Create a [Service Account](https://console.cloud.google.com/iam-admin/serviceaccounts) and download a **JSON key**.
3. Share your notes source folder in Google Drive with the service account's `client_email` as **Viewer**.
4. Paste the **full browser URL** of that Drive folder into the wizard (e.g., `https://drive.google.com/drive/folders/1AbC...`). Do not enter the folder's display name.
5. **Device-folder levels** (default `1`): Strips leading per-device subfolders (such as Boox's `Tablet A/Work/Note.pdf` and `Tablet B/Work/Note.pdf`) and keeps the most recently modified copy of each logical note. Set to `0` if PDFs sit directly in your shared folder hierarchy without device subfolders.
6. **Archive folder name** (default `GoogleDrive`): Optionally rename the output archive folder (for example, `Boox`).

### 2. reMarkable Connect

No local `rmapi` or Go installation is required.

1. On first setup, the wizard opens `https://my.remarkable.com/device/browser/connect`.
2. Copy the **one-time device code** and paste it into the hidden prompt.
3. The wizard exchanges that code for a persistent `RMAPI_DEVICE_TOKEN`. Each GitHub Actions run exchanges the device token for a fresh session token automatically.

---

## Configuring Gemini

1. Create an API key in [Google AI Studio](https://aistudio.google.com/apikey).
2. Paste it into the wizard to set `GEMINI_API_KEY`.
3. Review Google's API terms before syncing confidential or sensitive notes.

---

## Configuring Output Destinations

Choose at least one output destination:

### Private GitHub Repository *(Recommended Primary Output)*

Using a dedicated private GitHub repository gives the pipeline fast, atomic checkpoints before and during rendering/transcription, and keeps removed notes pruned cleanly.

1. Create a **separate private repository** (e.g., `your-user/my-writings`) initialized with a commit (such as a `README.md`).
2. Create a [Fine-grained Personal Access Token](https://github.com/settings/personal-access-tokens/new) scoped **only** to that private archive repository with **Contents: Read and write** permission.
3. Provide `owner/repository` and the token when prompted.

### Google Drive Output

> [!IMPORTANT]
> **Use OAuth for personal My Drive folders.** Google service accounts have zero storage quota for ordinary My Drive uploads (`storageQuotaExceeded`), even if shared as Editor. Only use a service account for a **Google Workspace Shared Drive** or domain-wide delegation.

- **Guided OAuth (default):** The wizard launches browser sign-in via `rclone` and asks for a target folder path (e.g., `Writings` or `Notes/Archive`, or blank for My Drive root).
- **Combined with OneDrive:** If you select both Google Drive and OneDrive, the wizard seeds a temporary config with Google OAuth so you can add OneDrive without touching your local rclone config.

### OneDrive Output

- Select `onedrive` in the interactive `rclone config` prompt (or supply `--rclone-config`) and enter a destination such as `onedrive:Documents/Writings`.

> [!WARNING]
> Keep cloud output folders separate from your Google Drive source folder so generated PDFs are never re-ingested as inputs.

---

## Updating Existing Credentials

For targeted fixes, you do not need to re-run the full wizard:

| Task | Command | Secrets Updated |
| :--- | :--- | :--- |
| Fix Google Drive source folder URL | `python3 scripts/configure_secrets.py --update-google-drive-folder` | `GOOGLE_DRIVE_FOLDER_ID` |
| Re-authenticate Google Drive output (when OneDrive is not configured) | `python3 scripts/configure_secrets.py --update-google-drive-output` | `OUTPUT_GOOGLE_DRIVE_REMOTE`, `RCLONE_CONFIG_CONTENT` |

*(On Windows, replace `python3` with `py`.)*

If both Google Drive and OneDrive cloud outputs are active, run the full wizard and select both cloud destinations so the shared `RCLONE_CONFIG_CONTENT` secret retains both remotes.
