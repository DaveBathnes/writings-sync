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
3. Choose one or both sources and at least one output. The wizard signs in to GitHub CLI if needed, opens setup pages, and explains what credentials to provide. On repeat setup, it offers to reuse an existing reMarkable device token and Gemini API key. Review the secrets it will change; secrets not listed are left untouched. Type `APPLY` to save the listed changes to your fork.
4. In GitHub, open **Actions → writings-sync → Run workflow** to start the first sync. Later runs are scheduled every 30 minutes, though GitHub may start them late.

For a one-off correction, you do not need to rerun the full setup. To fix a Google Drive source folder, run `py scripts/configure_secrets.py --update-google-drive-folder` (or `python3 scripts/configure_secrets.py --update-google-drive-folder` on macOS/Linux) from your fork's clone. Paste the folder's full browser URL when prompted; this updates only the `GOOGLE_DRIVE_FOLDER_ID` Actions secret and leaves all other secrets unchanged.

The wizard does not create accounts or grant access for you. It sends credentials to GitHub as Actions secrets and does not save them in your local checkout. GitHub does not reveal saved secret values, so the wizard can keep existing credentials without reading them. Secrets omitted from a setup run are no longer deleted; remove one manually from **Settings → Secrets and variables → Actions** if you intentionally want to delete it. Check the repository and secret list before typing `APPLY`.

## Sources

### Google Drive (for example, Boox)

The source is a Drive folder containing PDFs. Create a Google Cloud project, enable the Google Drive API, and create a service account with a JSON key. Share only the source folder with the service account as **Viewer**. When prompted, open your source folder in Google Drive and paste its full URL from the browser address bar (for example, `https://drive.google.com/drive/folders/1AbC...`); the wizard extracts the folder ID for you. The folder's display name (for example, `onyx`) is not its ID. Keep the device-folder setting at `1` for Boox's usual per-device folders; the newest copy of each note is selected. The archive folder is named `GoogleDrive` by default; you can choose `Boox` instead. If you already saved a folder name or the wrong link, update only `GOOGLE_DRIVE_FOLDER_ID` using the one-off command above. If a workflow reports a Drive 404, verify the folder URL and that the source folder is shared with the service account.

### reMarkable Cloud

No local `rmapi` installation or Go build is needed. The first setup opens the reMarkable sign-in page and exchanges your one-time device code for a device token. On later setup runs, the wizard reuses that saved token by default, so it does not add another device integration; choose not to reuse it only when you intend to register a replacement. Each workflow run uses the token to obtain a fresh, short-lived session token, so you don't need to supply or refresh one yourself. The workflow caches the `rmapi` executable, so Go setup and compilation are needed only on a cache miss. For the preferred PDF renderer, you can also provide the `token.json` file from the [Remarkable Sync Obsidian plugin](https://github.com/TimDommett/Remarkable-Sync---Obsidian-Plugin). Without it, the open-source [Remarks](https://github.com/Scrybbling-together/remarks) renderer is used. Remarks also extracts typed text, tags, and highlights. The workflow unpacks downloaded `.rmdoc` archives into the Xochitl-compatible layout Remarks expects; no manual unpacking is needed. Each document is staged with only its own page files before rendering, avoiding cross-document page lookups. The renderer is pinned to the current upstream Remarks revision and uses a compatible Nixpkgs revision with GLIBC 2.44 for its current native dependencies. Nix build outputs are cached so later runs can reuse the expensive build unless the cache is missed or build inputs change.

Remarks' upstream renderer currently defines profiles only for reMarkable 2 (`RM2`) and Paper Pro (`RMPP`), and the downloaded document metadata does not reliably identify the hardware model. This workflow adds Paper Pro Move and Paper Pure profiles. In **Settings → Secrets and variables → Actions → Variables**, optionally set `REMARKABLE_DEFAULT_DEVICE` to `Paper Pro`, `Paper Pro Move`, or `Paper Pure` (defaults to Paper Pro). For a mixed-device account, `REMARKABLE_DEVICE_MAP` can be a JSON object mapping document IDs—the UUIDs in filenames such as `Raw/reMarkable/<document-id>.metadata`—to those profile names, for example `{"<document-id>": "Paper Pro Move"}`. Per-document entries override the default. This selection only affects notebook pages without an attached PDF; pages with a backing PDF use that PDF's dimensions.

The workflow has separate sync, render, Gemini transcription, and publish stages. After downloading, it immediately publishes changed source archives (`Raw` and/or the Google Drive archive) and the transcription checkpoint before running the more failure-prone renderer or Gemini request. After a successful reMarkable render, it also publishes those PDFs and a render-complete marker before starting Gemini, so a later retry can skip Nix and reuse the PDFs. Gemini retries transient service errors; if the retry budget is exhausted, completed page transcriptions are saved and the source remains pending so a later scheduled run resumes from the first unfinished page instead of retranscribing completed pages.

Rendering warnings are not all equivalent to a failed run. `Unknown template name` means the source uses a template name not recognized by the renderer; handwriting rendering can continue, but check whether the expected page background is present. `Some data has not been read` or `Unknown block type` means an upstream parser encountered document-format data it does not understand; it continued in permissive mode, but inspect the affected document's output for missing content. `Chrome/Chromium not found` means Remarks selected its Cairo conversion fallback; this completed in the captured run. Its Fontconfig errors came from the container lacking a configured fonts file and writable cache; the build now supplies a Nix-generated config over RMC's bundled fonts and points the cache at a writable temporary directory. The old run's fatal error was Gemini's HTTP 503 overload response, not the renderer; that failure is now retried and checkpointed rather than losing all progress. The `Published ... fallback PDF(s)` line is an informational count: Remarks PDFs are copied only where the preferred plugin PDF is absent.

Scheduled runs still check the configured sources for changes. For reMarkable, the current `rmapi mget` step downloads the source archive before comparing its content fingerprint; this is how changes are detected. When nothing changed and no work is pending, the workflow skips rendering, transcription, and publishing. When a source changes, its archive is published during sync, reMarkable PDFs are published after rendering, and completed Markdown is published after transcription. A manual **Run workflow** also publishes all folders, which is useful when adding or changing an output destination.

## Where results go

Choose one or more destinations:

- **Google Drive:** when creating a remote in rclone, choose an authentication method. OAuth is usually simplest for a personal Drive: complete browser sign-in and leave `service_account_file` blank. Choose the full-access `drive` scope so the workflow can write files. For a service account, create/select a Google Cloud project, enable the Google Drive API, create a service account, and download its JSON key; you can reuse the key from the Google Drive source setup. Share the output folder with the service-account email as **Editor** (the source folder's **Viewer** access is not enough), and keep the JSON file available until setup finishes. When rclone asks for `service_account_file`, enter the full path. The wizard embeds the key in the Actions config, so the workflow will not depend on your computer's file path.
- **OneDrive:** choose OneDrive as the storage type in rclone and follow its sign-in prompts.
- In interactive setup, when the wizard pauses before `rclone config`, press Enter only when you're ready. Create a new remote if needed: choose **New remote**, give it a name such as `gdrive`, select the storage type, and follow the prompts. Then enter the destination folder, such as `gdrive:My writings` or `onedrive:Documents/My writings`; spaces are fine. You can reuse an existing remote instead.
- **Private GitHub repository:** create a separate private repository with an initial commit (for example, a README), then create a fine-grained token limited to that repository, with **Contents: read and write** permission. Enter it as `owner/my-writings`; the managed folders are stored at the repository root.

The managed folders (`Raw`, `reMarkable`, `Markdown`, and your Google Drive archive folder) are placed inside each selected cloud output folder, or at the root of the GitHub output repository. Cloud publishing only adds and updates files; it never deletes files from Google Drive or OneDrive. If a source note is moved or deleted, its old cloud output can remain and may be removed manually if you want. Keep cloud output folders separate from source folders to avoid adding generated files to your sources. The GitHub output repository remains synchronized: removed files under its managed folders are removed there, while files outside those folders are retained. The processor repository itself is read-only to the workflow; it does not store or publish your notes.

For rclone Google Drive remotes that use a service account, the setup wizard embeds the key in the Actions configuration so the workflow does not depend on a local credentials-file path. If an existing workflow reports that a `service_account_file` cannot be found, rerun the setup wizard with the same selections and apply the updated secrets.

## Transcription and privacy

New or changed PDFs are sent to Google's Gemini service for transcription. Unchanged files use their saved transcription, avoiding repeat AI requests. Requests are sent sequentially with a 12-second minimum gap by default (about 5 requests per minute), including retries. Google quotas vary by model and project tier; the active limits are shown in [Google AI Studio](https://ai.google.dev/gemini-api/docs/rate-limits), and published capacity is not guaranteed. To use a different minimum gap, set the optional `GEMINI_MIN_REQUEST_INTERVAL_SECONDS` repository Actions variable to a positive number of seconds (for example, `30` for at most 2 requests per minute). Choose a gap that stays below your model's active RPM quota; spacing does not guarantee staying within token, daily, spend, or other project usage limits. Transient API failures continue to use bounded retries and page checkpoints. Review Google's terms before sending sensitive notes.

Results include source archives, rendered reMarkable PDFs, and Markdown files using each original document name with a `.md` extension. reMarkable typed text is included when available, alongside the handwriting transcription and page breaks; the reMarkable folder structure is preserved. The Google Drive archive folder is `GoogleDrive` by default, or the name you selected in the wizard.

## Local checks

Install dependencies with `python -m pip install -r requirements.txt`, then run `python -m unittest discover -s tests -v`. The tests focus on externally visible contracts and failure recovery: source snapshots must be published before expensive work, transient Gemini failures must retry, and a later run must reuse completed page text and continue at the failed page. These tests are valuable because they reproduce the lost-work failure deterministically without making paid Gemini calls or touching real cloud folders. They do not prove that every reMarkable file format renders correctly; that requires checking real output (especially pages that emitted parser/template warnings) in the next workflow run.

## License

MIT. See [LICENSE](LICENSE).
