# Setup Guide

The setup wizard (`scripts/configure_secrets.py`) saves your credentials directly to GitHub Actions Secrets using `gh`. Nothing is stored in your repo checkout.

```bash
python3 scripts/configure_secrets.py                              # Standard setup (use `py` on Windows)
python3 scripts/configure_secrets.py --no-browser                 # Print URLs instead of opening browser tabs
python3 scripts/configure_secrets.py --rclone-config path/to.conf # Reuse an existing rclone config
```

The wizard automatically detects local Google service-account `.json` files (in the repo folder or `Downloads`), `GEMINI_API_KEY` in your environment, and existing `rclone.conf` remotes.

## 1. Sources

### Onyx Boox / PDF Tablets (Google Drive)

Uses a **read-only** Google Cloud service account so the workflow can only read the folder you share with it.

1. If you already have a service-account `.json` key, the wizard skips the Google Cloud setup pages. Otherwise, it opens the pages to create a project, enable the Google Drive API, and download a service-account JSON key.
2. Share your notes folder in Google Drive with that service account's `client_email` as **Viewer**.
3. Paste the folder's **browser URL** or **folder ID** into the wizard (not its display name).
4. **Device-folder levels** (default `1`): Strips top-level device folders (e.g. `Tablet A/Work/Note.pdf` and `Tablet B/Work/Note.pdf`) and keeps the newest copy of each note. Use `0` if you don't use per-device folders.
5. **Archive folder name** (default `GoogleDrive`): Rename if you like (for example, `Boox`).

### reMarkable Connect

1. The wizard opens `https://my.remarkable.com/device/browser/connect`.
2. Paste the one-time pairing code when prompted; the wizard exchanges it for a long-lived `RMAPI_DEVICE_TOKEN`.

## 2. Gemini

1. Create an API key in [Google AI Studio](https://aistudio.google.com/apikey) and paste it in.
2. **Tip:** Consumer Google AI Pro plans don't automatically cover API keys, though Pro subscribers can claim monthly Cloud credits inside AI Studio and link billing to move the key to the Paid tier.

## 3. Output Destinations

### Private GitHub Repository *(Recommended)*

1. Enter `owner/repository` (e.g., `your-name/my-writings`). If it doesn't exist yet, the wizard can create it as a private repo for you.
2. Create a [Fine-grained Personal Access Token](https://github.com/settings/personal-access-tokens/new?name=writings-sync-output&description=Read%2Fwrite+access+to+writings-sync+output+repo) scoped **only** to that private repo with **Contents: Read and write**.

### Google Drive Output

> [!IMPORTANT]
> Use **OAuth** for personal My Drive folders. Google service accounts have no upload quota on personal My Drive (`storageQuotaExceeded`).

The wizard opens Google sign-in in your browser and asks which Drive folder should receive the outputs.

### OneDrive Output

If `onedrive:` is already in your local `rclone.conf`, the wizard offers to reuse it. Otherwise it launches Microsoft sign-in in your browser and asks for a target folder (default `Documents/Writings`).

> [!WARNING]
> Keep output folders separate from your Google Drive source folder so generated PDFs aren't re-synced as inputs.

## Updating One Setting Later

| What you want to change | Command |
| :--- | :--- |
| Google Drive source folder URL | `python3 scripts/configure_secrets.py --update-google-drive-folder` |
| Google Drive output OAuth (when OneDrive isn't used) | `python3 scripts/configure_secrets.py --update-google-drive-output` |

*(On Windows, use `py` instead of `python3`. If both Google Drive and OneDrive are enabled, re-run the full wizard and select both so both stay in `RCLONE_CONFIG_CONTENT`.)*
