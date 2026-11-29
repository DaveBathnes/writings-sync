# writings-sync

Turn notes from a Google Drive folder (such as Boox PDFs) and reMarkable Cloud into Markdown and PDFs. GitHub Actions checks for changes every 30 minutes and sends the results to the storage locations you choose. This repository stores the processor code, not your notes.

## Get started

### You need

- Python 3.10 or newer ([download](https://www.python.org/downloads/)).
- [GitHub CLI](https://cli.github.com/). On Windows: `winget install --id GitHub.cli --exact`.
- [rclone](https://rclone.org/install/) if you want Google Drive or OneDrive for output. On Windows: `winget install --id Rclone.Rclone --exact`.

### Set it up

1. Fork this repository, enable GitHub Actions, and clone your fork.
2. In the cloned folder, run the setup wizard:

   ```powershell
   py scripts/configure_secrets.py
   ```

   On macOS or Linux, use `python3 scripts/configure_secrets.py`.
   If you already have an rclone config, pass its path to skip the interactive rclone setup: `py scripts/configure_secrets.py --rclone-config "C:\path\to\rclone.conf"` on Windows, or `python3 scripts/configure_secrets.py --rclone-config /path/to/rclone.conf` on macOS or Linux. The wizard validates the file with rclone and includes only the remotes you select.
3. Choose one or both sources and at least one output. The wizard signs in to GitHub CLI if needed, opens setup pages, and explains what credentials to provide. Review the secrets it will change, then type `APPLY` to save them to your fork.
4. In GitHub, open **Actions → writings-sync → Run workflow** to start the first sync. Later runs are scheduled every 30 minutes, though GitHub may start them late.

The wizard does not create accounts or grant access for you. It sends credentials to GitHub as Actions secrets and does not save them in your local checkout. Check the repository and secret list before typing `APPLY`.

## Sources

### Google Drive (for example, Boox)

The source is a Drive folder containing PDFs. Create a Google Cloud project, enable the Google Drive API, and create a service account with a JSON key. Share only the source folder with the service account as **Viewer**. The wizard asks for the key and folder ID (from the folder's URL). Keep the device-folder setting at `1` for Boox's usual per-device folders; the newest copy of each note is selected. The archive folder is named `GoogleDrive` by default; you can choose `Boox` instead.

### reMarkable Cloud

No local `rmapi` installation or Go build is needed. The setup wizard opens the reMarkable sign-in page and exchanges your one-time device code for a device token. Each workflow run uses it to obtain a fresh, short-lived session token, so you don't need to supply or refresh one yourself; the workflow builds `rmapi` on its runner. For the preferred PDF renderer, you can also provide the `token.json` file from the [Remarkable Sync Obsidian plugin](https://github.com/TimDommett/Remarkable-Sync---Obsidian-Plugin). Without it, the open-source [Remarks](https://github.com/Scrybbling-together/remarks) renderer is used. Remarks also extracts typed text, tags, and highlights.

## Where results go

Choose one or more destinations:

- **Google Drive:** when creating a remote in rclone, choose an authentication method. OAuth is usually simplest for a personal Drive: complete browser sign-in and leave `service_account_file` blank. Choose the full-access `drive` scope so the workflow can write files. For a service account, create/select a Google Cloud project, enable the Google Drive API, create a service account, and download its JSON key; you can reuse the key from the Google Drive source setup. Share the output folder with the service-account email as **Editor** (the source folder's **Viewer** access is not enough), and keep the JSON file available until setup finishes. When rclone asks for `service_account_file`, enter the full path. The wizard embeds the key in the Actions config, so the workflow will not depend on your computer's file path.
- **OneDrive:** choose OneDrive as the storage type in rclone and follow its sign-in prompts.
- In interactive setup, when the wizard pauses before `rclone config`, press Enter only when you're ready. Create a new remote if needed: choose **New remote**, give it a name such as `gdrive`, select the storage type, and follow the prompts. Then enter the destination folder, such as `gdrive:My writings` or `onedrive:Documents/My writings`; spaces are fine. You can reuse an existing remote instead.
- **Private GitHub repository:** create a separate private repository with an initial commit (for example, a README), then create a fine-grained token limited to that repository, with **Contents: read and write** permission. Enter it as `owner/my-writings`; the managed folders are stored at the repository root.

The managed folders (`Raw`, `reMarkable`, `Markdown`, and your Google Drive archive folder) are placed inside each selected cloud folder, or at the root of the GitHub repository. Outputs are mirrored there. Moving or deleting a source note removes its old output too, so keep unrelated files outside the managed folders. The processor repository itself is read-only to the workflow; it does not store or publish your notes.

For rclone Google Drive remotes that use a service account, the setup wizard embeds the key in the Actions configuration so the workflow does not depend on a local credentials-file path. If an existing workflow reports that a `service_account_file` cannot be found, rerun the setup wizard with the same selections and apply the updated secrets.

## Transcription and privacy

New or changed PDFs are sent to Google's Gemini service for transcription. Unchanged files use their saved transcription, avoiding repeat AI requests. Review Google's terms before sending sensitive notes.

Results include source archives, rendered reMarkable PDFs, and Markdown files with page breaks. The reMarkable folder structure is preserved. The Google Drive archive folder is `GoogleDrive` by default, or the name you selected in the wizard.

## Local checks

Install dependencies with `python -m pip install -r requirements.txt`, then run `python -m unittest discover -s tests -v`.

## License

MIT. See [LICENSE](LICENSE).
