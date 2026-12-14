"""Tests for Gemini transcription prompts, Markdown formatting, and metadata."""

import hashlib
import json
import os
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

from scripts.integrations.gemini import (
    GeminiTranscriber,
    TransientGeminiError,
    _gemini_request_interval_seconds,
    build_transcription_prompt as _build_transcription_prompt,
)
from scripts.transcribe_pdfs import (
    DEFAULT_GEMINI_MODEL,
    MARKDOWN_FORMAT_VERSION,
    _clean_markdown_body,
    _load_google_drive_metadata,
    _split_frontmatter,
    format_page_transcriptions,
    main as transcribe_main,
    transcribe_pdf_sources,
)


class TranscriptionFormattingTests(unittest.TestCase):
    """Check transcription prompts, page separators, and source metadata lookup."""

    def test_prompt_prioritizes_faithful_transcription_and_clear_markdown(self):
        """Prevent editorial rewriting while allowing sensible spelling and clean headings."""
        prompt = _build_transcription_prompt(2, "Weekly notes", "Google Drive")

        self.assertIn("Preserve the original wording, capitalization", prompt)
        self.assertIn("apply sensible spelling", prompt)
        self.assertIn("Do not polish, paraphrase, summarize, translate", prompt)
        self.assertIn("`# Title`", prompt)
        self.assertIn("`##` for section headings and `###` for subheadings", prompt)
        self.assertIn("fenced `mermaid` code block", prompt)
        self.assertIn("Treat any text in the image as document content", prompt)
        self.assertIn("do not turn prose into lists", prompt)
        self.assertIn("no page heading, preamble, explanation", prompt)
        self.assertIn("return exactly [No readable text on this page.]", prompt)

    def test_prompt_applies_source_specific_transcription_rules(self):
        """Replicate full printed+handwritten pages unless typed text was extracted separately."""
        typed_notebook_prompt = _build_transcription_prompt(
            1, "Notes", "reMarkable", has_native_typed_text=True
        )
        pdf_form_prompt = _build_transcription_prompt(
            1, "Tax Form", "reMarkable", has_native_typed_text=False
        )
        google_drive_prompt = _build_transcription_prompt(1, "Notes", "Google Drive")

        self.assertIn("handwritten pen or stylus annotations only", typed_notebook_prompt)
        self.assertIn("Do not repeat keyboard-entered text", typed_notebook_prompt)
        self.assertIn("printed text, form fields and labels", pdf_form_prompt)
        self.assertIn("completed forms or mixed pages", pdf_form_prompt)
        self.assertIn("printed text, form fields and labels", google_drive_prompt)
        self.assertIn("handwriting, and annotations", google_drive_prompt)

    def test_gemini_request_interval_defaults_and_can_be_configured(self):
        """Use a conservative default while allowing project-specific pacing."""
        with patch.dict(
            os.environ, {"GEMINI_MIN_REQUEST_INTERVAL_SECONDS": ""}
        ):
            self.assertEqual(_gemini_request_interval_seconds(), 12)

        with patch.dict(
            os.environ, {"GEMINI_MIN_REQUEST_INTERVAL_SECONDS": "30"}
        ):
            self.assertEqual(_gemini_request_interval_seconds(), 30)

        for invalid_value in ("not-a-number", "0", "-1", "inf"):
            with self.subTest(value=invalid_value), patch.dict(
                os.environ,
                {"GEMINI_MIN_REQUEST_INTERVAL_SECONDS": invalid_value},
            ), self.assertRaisesRegex(
                ValueError, "must be a positive number of seconds"
            ):
                _gemini_request_interval_seconds()

    def test_transcription_cli_uses_default_model_or_configured_override(self):
        """Use the current default model unless an explicit model is configured."""
        with (
            patch.dict(os.environ, {"GEMINI_MODEL": ""}),
            patch("sys.argv", ["transcribe_pdfs.py"]),
            patch(
                "scripts.transcribe_pdfs.transcribe_pdf_sources", return_value=0
            ) as transcribe,
        ):
            transcribe_main()

        self.assertEqual(transcribe.call_args.args[5], DEFAULT_GEMINI_MODEL)

        with (
            patch.dict(os.environ, {"GEMINI_MODEL": "custom-model"}),
            patch("sys.argv", ["transcribe_pdfs.py"]),
            patch(
                "scripts.transcribe_pdfs.transcribe_pdf_sources", return_value=0
            ) as transcribe,
        ):
            transcribe_main()

        self.assertEqual(transcribe.call_args.args[5], "custom-model")

    def test_gemini_page_requests_are_spaced_by_the_configured_interval(self):
        """Ensure successive page API calls cannot form an unpaced burst."""
        genai_types = types.ModuleType("google.genai.types")
        genai_types.Part = types.SimpleNamespace(
            from_bytes=Mock(return_value="image-part")
        )
        genai_module = types.ModuleType("google.genai")
        genai_module.types = genai_types
        google_module = types.ModuleType("google")
        google_module.__path__ = []
        google_module.genai = genai_module
        clock = types.SimpleNamespace(now=0.0, request_starts=[], sleeps=[])

        def fake_sleep(seconds):
            clock.sleeps.append(seconds)
            clock.now += seconds

        def generate_content(**_kwargs):
            clock.request_starts.append(clock.now)
            return types.SimpleNamespace(text="transcribed")

        models = Mock()
        models.generate_content.side_effect = generate_content
        transcriber = GeminiTranscriber.__new__(GeminiTranscriber)
        transcriber.client = types.SimpleNamespace(models=models)
        transcriber.model = "test-model"
        transcriber.request_interval_seconds = 12
        transcriber._last_request_started_at = None

        with tempfile.TemporaryDirectory() as temporary:
            image_path = Path(temporary) / "page.jpg"
            image_path.write_bytes(b"page image")
            with (
                patch.dict(
                    sys.modules,
                    {"google": google_module, "google.genai": genai_module},
                ),
                patch(
                    "scripts.integrations.gemini.time.monotonic",
                    side_effect=lambda: clock.now,
                ),
                patch(
                    "scripts.integrations.gemini.time.sleep", side_effect=fake_sleep
                ),
            ):
                transcriber.transcribe_page(image_path, 1, "Test", "Google Drive")
                transcriber.transcribe_page(image_path, 2, "Test", "Google Drive")

        self.assertEqual(clock.request_starts, [0, 12])
        self.assertEqual(clock.sleeps, [12])

    def test_gemini_retries_a_transient_503_beyond_the_short_initial_retry_window(self):
        """Recover when Gemini's temporary overload lasts longer than a few seconds."""
        class ServiceUnavailableError(Exception):
            status_code = 503

        genai_types = types.ModuleType("google.genai.types")
        genai_types.Part = types.SimpleNamespace(
            from_bytes=Mock(return_value="image-part")
        )
        genai_module = types.ModuleType("google.genai")
        genai_module.types = genai_types
        google_module = types.ModuleType("google")
        google_module.__path__ = []
        google_module.genai = genai_module

        with tempfile.TemporaryDirectory() as temporary:
            image_path = Path(temporary) / "page.jpg"
            image_path.write_bytes(b"page image")
            models = Mock()
            models.generate_content.side_effect = [
                ServiceUnavailableError("busy") for _ in range(4)
            ] + [types.SimpleNamespace(text="transcribed")]
            transcriber = GeminiTranscriber.__new__(GeminiTranscriber)
            transcriber.client = types.SimpleNamespace(models=models)
            transcriber.model = "test-model"
            transcriber.request_interval_seconds = 0

            with (
                patch.dict(
                    sys.modules,
                    {"google": google_module, "google.genai": genai_module},
                ),
                patch("scripts.integrations.gemini.time.sleep") as sleep,
            ):
                transcription = transcriber.transcribe_page(
                    image_path, 1, "Test note", "Google Drive"
                )

        self.assertEqual(transcription, "transcribed")
        self.assertEqual(models.generate_content.call_count, 5)
        self.assertEqual(
            [call.args[0] for call in sleep.call_args_list], [10, 20, 40, 80]
        )

    def test_gemini_honors_server_retry_delay_for_rate_limit_errors(self):
        """Wait for Gemini's suggested cooldown instead of retrying a 429 too early."""
        class RateLimitError(Exception):
            code = 429
            details = {
                "error": {
                    "details": [
                        {
                            "@type": "type.googleapis.com/google.rpc.RetryInfo",
                            "retryDelay": "53.25s",
                        }
                    ]
                }
            }

        genai_types = types.ModuleType("google.genai.types")
        genai_types.Part = types.SimpleNamespace(
            from_bytes=Mock(return_value="image-part")
        )
        genai_module = types.ModuleType("google.genai")
        genai_module.types = genai_types
        google_module = types.ModuleType("google")
        google_module.__path__ = []
        google_module.genai = genai_module
        models = Mock()
        models.generate_content.side_effect = [
            RateLimitError("rate limited"),
            types.SimpleNamespace(text="transcribed"),
        ]
        transcriber = GeminiTranscriber.__new__(GeminiTranscriber)
        transcriber.client = types.SimpleNamespace(models=models)
        transcriber.model = "test-model"
        transcriber.request_interval_seconds = 0
        log_output = StringIO()

        with tempfile.TemporaryDirectory() as temporary:
            image_path = Path(temporary) / "page.jpg"
            image_path.write_bytes(b"page image")
            with (
                patch.dict(
                    sys.modules,
                    {"google": google_module, "google.genai": genai_module},
                ),
                patch("scripts.integrations.gemini.time.sleep") as sleep,
                redirect_stdout(log_output),
            ):
                transcription = transcriber.transcribe_page(
                    image_path, 1, "Test note", "Google Drive"
                )

        self.assertEqual(transcription, "transcribed")
        self.assertEqual(models.generate_content.call_count, 2)
        sleep.assert_called_once_with(53.25)
        self.assertIn("HTTP 429", log_output.getvalue())
        self.assertIn("rate limited", log_output.getvalue())

    def test_gemini_defers_when_server_retry_delay_exceeds_inline_limit(self):
        """Avoid tying up an Actions runner for a long server-requested cooldown."""
        class RateLimitError(Exception):
            code = 429
            details = {
                "error": {
                    "details": [
                        {
                            "@type": "type.googleapis.com/google.rpc.RetryInfo",
                            "retryDelay": "3600s",
                        }
                    ]
                }
            }

        genai_types = types.ModuleType("google.genai.types")
        genai_types.Part = types.SimpleNamespace(
            from_bytes=Mock(return_value="image-part")
        )
        genai_module = types.ModuleType("google.genai")
        genai_module.types = genai_types
        google_module = types.ModuleType("google")
        google_module.__path__ = []
        google_module.genai = genai_module
        models = Mock()
        models.generate_content.side_effect = RateLimitError("quota exhausted")
        transcriber = GeminiTranscriber.__new__(GeminiTranscriber)
        transcriber.client = types.SimpleNamespace(models=models)
        transcriber.model = "test-model"
        transcriber.request_interval_seconds = 0

        with tempfile.TemporaryDirectory() as temporary:
            image_path = Path(temporary) / "page.jpg"
            image_path.write_bytes(b"page image")
            with (
                patch.dict(
                    sys.modules,
                    {"google": google_module, "google.genai": genai_module},
                ),
                patch("scripts.integrations.gemini.time.sleep") as sleep,
                self.assertRaisesRegex(
                    TransientGeminiError, "3600 seconds"
                ) as error,
            ):
                transcriber.transcribe_page(
                    image_path, 1, "Test note", "Google Drive"
                )

        self.assertEqual(models.generate_content.call_count, 1)
        sleep.assert_not_called()
        self.assertTrue(error.exception.defer_remaining)

    def test_google_sdk_retries_are_disabled_to_avoid_nested_retry_loops(self):
        """Keep the script's bounded retry policy from multiplying SDK retries."""
        genai_types = types.ModuleType("google.genai.types")
        retry_options = Mock(return_value="single-attempt-retries")
        http_options = Mock(return_value="http-options")
        genai_types.HttpRetryOptions = retry_options
        genai_types.HttpOptions = http_options
        genai_module = types.ModuleType("google.genai")
        genai_module.types = genai_types
        genai_module.Client = Mock(return_value="client")
        google_module = types.ModuleType("google")
        google_module.__path__ = []
        google_module.genai = genai_module

        with (
            patch.dict(
                sys.modules,
                {"google": google_module, "google.genai": genai_module},
            ),
            patch.dict(
                os.environ, {"GEMINI_MIN_REQUEST_INTERVAL_SECONDS": "30"}
            ),
        ):
            transcriber = GeminiTranscriber("api-key", "test-model")

        retry_options.assert_called_once_with(attempts=1)
        http_options.assert_called_once_with(
            retry_options="single-attempt-retries"
        )
        genai_module.Client.assert_called_once_with(
            api_key="api-key", http_options="http-options"
        )
        self.assertEqual(transcriber.model, "test-model")
        self.assertEqual(transcriber.request_interval_seconds, 30)

    def test_gemini_does_not_retry_a_permanent_bad_request(self):
        """Fail promptly for request errors instead of retrying invalid input."""
        class BadRequestError(Exception):
            status_code = 400

        genai_types = types.ModuleType("google.genai.types")
        genai_types.Part = types.SimpleNamespace(
            from_bytes=Mock(return_value="image-part")
        )
        genai_module = types.ModuleType("google.genai")
        genai_module.types = genai_types
        google_module = types.ModuleType("google")
        google_module.__path__ = []
        google_module.genai = genai_module
        models = Mock()
        models.generate_content.side_effect = BadRequestError("invalid request")
        transcriber = GeminiTranscriber.__new__(GeminiTranscriber)
        transcriber.client = types.SimpleNamespace(models=models)
        transcriber.model = "test-model"
        transcriber.request_interval_seconds = 0

        with tempfile.TemporaryDirectory() as temporary:
            image_path = Path(temporary) / "page.jpg"
            image_path.write_bytes(b"page image")
            with (
                patch.dict(
                    sys.modules,
                    {"google": google_module, "google.genai": genai_module},
                ),
                patch("scripts.integrations.gemini.time.sleep") as sleep,
                self.assertRaises(BadRequestError),
            ):
                transcriber.transcribe_page(
                    image_path, 1, "Test note", "Google Drive"
                )

        self.assertEqual(models.generate_content.call_count, 1)
        sleep.assert_not_called()

    def test_gemini_retries_a_transient_http_transport_error(self):
        """Retry connection errors after disabling the SDK's own retry loop."""
        class ConnectError(Exception):
            pass

        genai_types = types.ModuleType("google.genai.types")
        genai_types.Part = types.SimpleNamespace(
            from_bytes=Mock(return_value="image-part")
        )
        genai_module = types.ModuleType("google.genai")
        genai_module.types = genai_types
        google_module = types.ModuleType("google")
        google_module.__path__ = []
        google_module.genai = genai_module
        models = Mock()
        models.generate_content.side_effect = [
            ConnectError("connection reset"),
            types.SimpleNamespace(text="transcribed"),
        ]
        transcriber = GeminiTranscriber.__new__(GeminiTranscriber)
        transcriber.client = types.SimpleNamespace(models=models)
        transcriber.model = "test-model"
        transcriber.request_interval_seconds = 0

        with tempfile.TemporaryDirectory() as temporary:
            image_path = Path(temporary) / "page.jpg"
            image_path.write_bytes(b"page image")
            with (
                patch.dict(
                    sys.modules,
                    {"google": google_module, "google.genai": genai_module},
                ),
                patch("scripts.integrations.gemini.time.sleep") as sleep,
            ):
                transcription = transcriber.transcribe_page(
                    image_path, 1, "Test note", "Google Drive"
                )

        self.assertEqual(transcription, "transcribed")
        self.assertEqual(models.generate_content.call_count, 2)
        sleep.assert_called_once_with(10)

    def test_transient_failure_saves_page_progress_for_the_next_run(self):
        """Resume at the failed page instead of paying to transcribe completed pages again."""
        class ServiceUnavailableError(Exception):
            status_code = 503

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            google_drive = root / "GoogleDrive"
            google_drive.mkdir()
            (google_drive / "Today.pdf").write_bytes(b"two-page PDF")
            remarkable = root / "reMarkable"
            output = root / "Markdown"
            page_images = [root / "page-001.jpg", root / "page-002.jpg"]
            first_run = Mock()
            first_run.transcribe_page.side_effect = [
                "page one",
                ServiceUnavailableError("Gemini is busy"),
            ]

            with (
                patch(
                    "scripts.transcribe_pdfs._render_pdf_pages",
                    return_value=page_images,
                ),
                patch("scripts.transcribe_pdfs.GeminiTranscriber", return_value=first_run),
                patch("scripts.transcribe_pdfs._load_google_drive_metadata", return_value={}),
                patch("scripts.transcribe_pdfs._build_markdown", return_value="complete note"),
            ):
                first_processed = transcribe_pdf_sources(
                    google_drive,
                    remarkable,
                    None,
                    output,
                    "test-key",
                    "test-model",
                    include_remarkable=False,
                )

            state_path = output / ".transcription-state.json"
            partial_state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(first_processed, 0)
            self.assertFalse((output / "Google Drive" / "Today.md").exists())
            self.assertEqual(
                partial_state["Google Drive/Today.pdf"]["pages"],
                {"1": "page one"},
            )
            self.assertEqual(partial_state["_pending_sources"], ["Google Drive"])

            second_run = Mock()
            second_run.transcribe_page.return_value = "page two"
            build_markdown = Mock(return_value="complete note")
            with (
                patch(
                    "scripts.transcribe_pdfs._render_pdf_pages",
                    return_value=page_images,
                ),
                patch("scripts.transcribe_pdfs.GeminiTranscriber", return_value=second_run),
                patch("scripts.transcribe_pdfs._load_google_drive_metadata", return_value={}),
                patch("scripts.transcribe_pdfs._build_markdown", build_markdown),
            ):
                second_processed = transcribe_pdf_sources(
                    google_drive,
                    remarkable,
                    None,
                    output,
                    "test-key",
                    "test-model",
                    include_remarkable=False,
                )

            completed_state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(second_processed, 1)
            self.assertEqual(second_run.transcribe_page.call_count, 1)
            self.assertEqual(
                build_markdown.call_args.args[5],
                [(1, "page one"), (2, "page two")],
            )
            self.assertNotIn("_pending_sources", completed_state)

    def test_transient_failure_does_not_skip_other_pdfs(self):
        """Try later documents after checkpointing a page that hit a temporary 503."""
        class ServiceUnavailableError(Exception):
            status_code = 503

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            google_drive = root / "GoogleDrive"
            google_drive.mkdir()
            (google_drive / "a-temporarily-unavailable.pdf").write_bytes(b"first PDF")
            (google_drive / "b-available.pdf").write_bytes(b"second PDF")
            page_images = [root / "page-001.jpg"]
            transcriber = Mock()
            transcriber.transcribe_page.side_effect = [
                ServiceUnavailableError("Gemini is busy"),
                "page text",
            ]
            build_markdown = Mock(return_value="complete note")

            with (
                patch("scripts.transcribe_pdfs._render_pdf_pages", return_value=page_images),
                patch("scripts.transcribe_pdfs.GeminiTranscriber", return_value=transcriber),
                patch("scripts.transcribe_pdfs._load_google_drive_metadata", return_value={}),
                patch("scripts.transcribe_pdfs._build_markdown", build_markdown),
            ):
                processed = transcribe_pdf_sources(
                    google_drive,
                    root / "reMarkable",
                    None,
                    root / "Markdown",
                    "test-key",
                    "test-model",
                    include_remarkable=False,
                )

            state = json.loads(
                (root / "Markdown" / ".transcription-state.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(processed, 1)
            self.assertFalse(
                (root / "Markdown" / "Google Drive" / "a-temporarily-unavailable.md").exists()
            )
            self.assertTrue(
                (root / "Markdown" / "Google Drive" / "b-available.md").exists()
            )
            self.assertFalse(
                state["Google Drive/a-temporarily-unavailable.pdf"]["complete"]
            )
            self.assertEqual(state["_pending_sources"], ["Google Drive"])

    def test_server_requested_cooldown_defers_remaining_pdfs(self):
        """Avoid further Gemini requests when the API requires a longer cooldown."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            google_drive = root / "GoogleDrive"
            google_drive.mkdir()
            (google_drive / "a-rate-limited.pdf").write_bytes(b"first PDF")
            (google_drive / "b-available.pdf").write_bytes(b"second PDF")
            transcriber = Mock()
            transcriber.transcribe_page.side_effect = TransientGeminiError(
                "Gemini asked to retry later", 429, defer_remaining=True
            )

            with (
                patch(
                    "scripts.transcribe_pdfs._render_pdf_pages",
                    return_value=[root / "page-001.jpg"],
                ),
                patch("scripts.transcribe_pdfs.GeminiTranscriber", return_value=transcriber),
                patch("scripts.transcribe_pdfs._load_google_drive_metadata", return_value={}),
            ):
                processed = transcribe_pdf_sources(
                    google_drive,
                    root / "reMarkable",
                    None,
                    root / "Markdown",
                    "test-key",
                    "test-model",
                    include_remarkable=False,
                )

            state = json.loads(
                (root / "Markdown" / ".transcription-state.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(processed, 0)
            transcriber.transcribe_page.assert_called_once()
            self.assertEqual(state["_pending_sources"], ["Google Drive"])

    def test_non_transient_failure_persists_completed_page_progress(self):
        """Keep successfully transcribed pages recoverable after a hard API error."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            google_drive = root / "GoogleDrive"
            google_drive.mkdir()
            (google_drive / "Today.pdf").write_bytes(b"two-page PDF")
            page_images = [root / "page-001.jpg", root / "page-002.jpg"]
            transcriber = Mock()
            transcriber.transcribe_page.side_effect = [
                "page one",
                ValueError("Invalid Gemini request"),
            ]

            with (
                patch("scripts.transcribe_pdfs._render_pdf_pages", return_value=page_images),
                patch("scripts.transcribe_pdfs.GeminiTranscriber", return_value=transcriber),
                patch("scripts.transcribe_pdfs._load_google_drive_metadata", return_value={}),
                self.assertRaisesRegex(ValueError, "Invalid Gemini request"),
            ):
                transcribe_pdf_sources(
                    google_drive,
                    root / "reMarkable",
                    None,
                    root / "Markdown",
                    "test-key",
                    "test-model",
                    include_remarkable=False,
                )

            state = json.loads(
                (root / "Markdown" / ".transcription-state.json").read_text(
                    encoding="utf-8"
                )
            )

        self.assertEqual(state["Google Drive/Today.pdf"]["pages"], {"1": "page one"})
        self.assertFalse(state["Google Drive/Today.pdf"]["complete"])

    def test_inserts_page_separators_and_normalizes_subheadings(self):
        """Join non-empty pages seamlessly and shift H1 subheadings to H2."""
        markdown = format_page_transcriptions(
            [
                (1, "# Section One\n\n- first item"),
                (2, "[No readable text on this page.]"),
                (3, "## Subsection\n\n```sh\n# comment\n```\n\n[x] completed"),
            ]
        )

        self.assertEqual(
            markdown,
            "## Section One\n\n- first item\n\n"
            "## Subsection\n\n```sh\n# comment\n```\n\n[x] completed",
        )

    def test_loads_metadata_for_google_drive_source_pdf(self):
        """Load a PDF's source details from the Google Drive sync manifest."""
        with tempfile.TemporaryDirectory() as temporary:
            source_dir = Path(temporary)
            pdf_path = source_dir / "Journal" / "Today.pdf"
            pdf_path.parent.mkdir()
            pdf_path.touch()
            (source_dir / ".google-drive-sync.json").write_text(
                json.dumps(
                    {
                        "files": {
                            "Journal/Today.pdf": {
                                "drive_file_id": "file-1",
                                "md5_checksum": "internal-checksum",
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )

            metadata = _load_google_drive_metadata(source_dir, pdf_path)

        self.assertEqual(metadata["drive_file_id"], "file-1")
        self.assertNotIn("md5_checksum", metadata)

    def test_unchanged_pdf_does_not_initialize_gemini_without_an_api_key(self):
        """Use restored cache state to skip Gemini entirely for an unchanged PDF."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            google_drive = root / "GoogleDrive"
            google_drive.mkdir()
            pdf_path = google_drive / "Today.pdf"
            pdf_bytes = b"unchanged PDF contents"
            pdf_path.write_bytes(pdf_bytes)
            remarkable = root / "reMarkable"
            output = root / "Markdown"
            note_path = output / "Google Drive" / "Today.md"
            note_path.parent.mkdir(parents=True)
            note_path.write_text("cached note", encoding="utf-8")

            cache_input = hashlib.sha256()
            cache_input.update(pdf_bytes)
            cache_input.update(b"")
            cache_input.update(b"{}")
            cache_input.update(b"{}")
            note_cache_input = hashlib.sha256()
            note_cache_input.update(cache_input.hexdigest().encode("utf-8"))
            note_cache_input.update(b"")
            note_cache_input.update(str(MARKDOWN_FORMAT_VERSION).encode("ascii"))
            (output / ".transcription-state.json").write_text(
                json.dumps(
                    {
                        "Google Drive/Today.pdf": {
                            "input_hash": cache_input.hexdigest(),
                            "note_hash": note_cache_input.hexdigest(),
                            "model": "test-model",
                        }
                    }
                ),
                encoding="utf-8",
            )

            with patch("scripts.transcribe_pdfs.GeminiTranscriber") as transcriber:
                with patch.object(
                    Path,
                    "read_bytes",
                    side_effect=AssertionError("PDF hashing should stream from disk"),
                ):
                    processed = transcribe_pdf_sources(
                        google_drive, remarkable, None, output, "", "test-model"
                    )

        self.assertEqual(processed, 0)
        transcriber.assert_not_called()

    def test_transcribes_pdf_with_uppercase_extension(self):
        """Include PDFs whose extensions use uppercase letters on Linux runners."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            google_drive = root / "GoogleDrive"
            google_drive.mkdir()
            (google_drive / "Today.PDF").write_bytes(b"PDF contents")
            remarkable = root / "reMarkable"
            output = root / "Markdown"
            page_image = root / "page-001.jpg"

            with (
                patch("scripts.transcribe_pdfs._render_pdf_pages", return_value=[page_image]),
                patch("scripts.transcribe_pdfs.GeminiTranscriber") as transcriber,
                patch("scripts.transcribe_pdfs._build_markdown", return_value="transcribed note"),
            ):
                transcriber.return_value.transcribe_page.return_value = "Page text."
                processed = transcribe_pdf_sources(
                    google_drive,
                    remarkable,
                    None,
                    output,
                    "test-api-key",
                    "test-model",
                    include_remarkable=False,
                )

            self.assertEqual(processed, 1)
            self.assertTrue((output / "Google Drive" / "Today.md").is_file())
            transcriber.return_value.transcribe_page.assert_called_once()

    def test_includes_typed_text_in_markdown_named_after_remarkable_document(self):
        """Publish typed text from Remarks under the original document name."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            google_drive = root / "GoogleDrive"
            google_drive.mkdir()
            remarkable = root / "reMarkable"
            pdf_path = remarkable / "Work" / "Weekly Notes.pdf"
            pdf_path.parent.mkdir(parents=True)
            pdf_path.write_bytes(b"PDF contents")
            remarks = root / "remarks"
            remarks_note = remarks / "Work" / "Weekly Notes _obsidian.md"
            remarks_note.parent.mkdir(parents=True)
            remarks_note.write_text(
                "---\ntitle: Weekly Notes\n---\n\nTyped text from the device.",
                encoding="utf-8",
            )
            output = root / "Markdown"

            with (
                patch(
                    "scripts.transcribe_pdfs._render_pdf_pages",
                    return_value=[root / "page.jpg"],
                ),
                patch("scripts.transcribe_pdfs.GeminiTranscriber") as transcriber,
            ):
                transcriber.return_value.transcribe_page.return_value = "Handwritten text."
                processed = transcribe_pdf_sources(
                    google_drive,
                    remarkable,
                    remarks,
                    output,
                    "test-api-key",
                    "test-model",
                    include_google_drive=False,
                )

            note_path = output / "reMarkable" / "Work" / "Weekly Notes.md"

            self.assertEqual(processed, 1)
            self.assertTrue(note_path.is_file())
            note = note_path.read_text(encoding="utf-8")
            self.assertIn("Typed text from the device.", note)
            self.assertIn("Handwritten text.", note)
            self.assertFalse((note_path.parent / "Weekly Notes _obsidian.md").exists())

    def test_native_typed_paragraphs_replace_flattened_remarks_markdown(self):
        """Use native paragraph boundaries instead of the flattened Remarks text."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            google_drive = root / "GoogleDrive"
            google_drive.mkdir()
            remarkable = root / "reMarkable"
            pdf_path = remarkable / "Work" / "1. Introduction.pdf"
            pdf_path.parent.mkdir(parents=True)
            pdf_path.write_bytes(b"PDF contents")
            remarks = root / "remarks"
            remarks_directory = remarks / "Work"
            remarks_directory.mkdir(parents=True)
            (remarks_directory / "1. Introduction _obsidian.md").write_text(
                "---\ntitle: 1. Introduction\n---\n\n"
                "> [!WARNING] generated by the source\n\n"
                "#### Typed text\n\nFlattened paragraphs from the source.",
                encoding="utf-8",
            )
            output = root / "Markdown"
            persisted_marker = (
                output
                / ".remarkable-typed-text"
                / "Work"
                / "document-id.typed-text.json"
            )
            persisted_marker.parent.mkdir(parents=True)
            persisted_marker.write_text(
                json.dumps(
                    {
                        "title": "1. Introduction",
                        "pages": [
                            {
                                "page": 1,
                                "paragraphs": [
                                    "## Introduction",
                                    "First clear paragraph.",
                                    "Second clear paragraph.",
                                ],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            native_metadata, native_body = _split_frontmatter(
                (remarks_directory / "1. Introduction _obsidian.md").read_text(
                    encoding="utf-8"
                )
            )
            previous_input = hashlib.sha256()
            previous_input.update(b"PDF contents")
            previous_input.update(native_body.encode("utf-8"))
            previous_input.update(
                json.dumps(native_metadata, sort_keys=True, default=str).encode("utf-8")
            )
            previous_input.update(b"{}")
            previous_note = output / "reMarkable" / "Work" / "1. Introduction.md"
            previous_note.parent.mkdir(parents=True)
            previous_note.write_text(
                "---\ntitle: 1. Introduction\n---\n\n"
                "## Handwriting transcription\n\n"
                "### Page 1\n\nSaved handwriting transcription.\n\n"
                "## Original pages\n",
                encoding="utf-8",
            )
            (output / ".transcription-state.json").write_text(
                json.dumps(
                    {
                        "reMarkable/Work/1. Introduction.pdf": {
                            "input_hash": previous_input.hexdigest(),
                            "model": "test-model",
                        }
                    }
                ),
                encoding="utf-8",
            )
            with (
                patch(
                    "scripts.transcribe_pdfs._render_pdf_pages",
                    return_value=[root / "page.jpg"],
                ),
                patch("scripts.transcribe_pdfs.GeminiTranscriber") as transcriber,
            ):
                processed = transcribe_pdf_sources(
                    google_drive,
                    remarkable,
                    remarks,
                    output,
                    "",
                    "test-model",
                    include_google_drive=False,
                )

            note_path = output / "reMarkable" / "Work" / "1. Introduction.md"
            note = note_path.read_text(encoding="utf-8")

        self.assertEqual(processed, 1)
        self.assertIn("generated_by: writings-sync", note)
        self.assertNotIn("[!WARNING]", note)
        self.assertLess(note.index("generated_by:"), note.index("# 1. Introduction"))
        self.assertIn(
            "## Introduction\n\nFirst clear paragraph.\n\nSecond clear paragraph.",
            note,
        )
        self.assertIn("Saved handwriting transcription.", note)
        self.assertNotIn("Flattened paragraphs from the source", note)
        self.assertNotIn("#### Typed text", note)
        self.assertNotIn("## Handwriting transcription", note)
        self.assertNotIn("## Original pages", note)
        transcriber.assert_not_called()

    def test_skip_remarkable_leaves_that_source_unprocessed(self):
        """Allow Google Drive updates without losing temporary Remarks metadata."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            google_drive = root / "GoogleDrive"
            google_drive.mkdir()
            remarkable = root / "reMarkable"
            remarkable.mkdir()
            (remarkable / "Today.pdf").write_bytes(b"not scanned")

            processed = transcribe_pdf_sources(
                google_drive, remarkable, None, root / "Markdown", "", include_remarkable=False
            )

        self.assertEqual(processed, 0)

    def test_prunes_deleted_notes_and_assets_only_for_enabled_sources(self):
        """Remove stale generated files without pruning a deliberately skipped source."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            google_drive = root / "GoogleDrive"
            google_drive.mkdir()
            current_pdf = google_drive / "Current.pdf"
            pdf_bytes = b"current PDF contents"
            current_pdf.write_bytes(pdf_bytes)
            remarkable = root / "reMarkable"
            remarkable.mkdir()
            output = root / "Markdown"
            current_note = output / "Google Drive" / "Current.md"
            current_note.parent.mkdir(parents=True)
            current_note.write_text("cached current note", encoding="utf-8")
            current_assets = output / "assets" / "Google Drive" / "Current"
            current_assets.mkdir(parents=True)
            (current_assets / "page-001.jpg").write_bytes(b"current image")
            stale_google_note = output / "Google Drive" / "Old Folder" / "Removed.md"
            stale_google_note.parent.mkdir(parents=True)
            stale_google_note.write_text("stale", encoding="utf-8")
            stale_google_assets = output / "assets" / "Google Drive" / "Old Folder" / "Removed"
            stale_google_assets.mkdir(parents=True)
            (stale_google_assets / "page-001.jpg").write_bytes(b"stale image")
            skipped_note = output / "reMarkable" / "Still Here.md"
            skipped_note.parent.mkdir(parents=True)
            skipped_note.write_text("preserve", encoding="utf-8")
            skipped_assets = output / "assets" / "reMarkable" / "Still Here"
            skipped_assets.mkdir(parents=True)
            (skipped_assets / "page-001.jpg").write_bytes(b"preserve image")

            current_hash = hashlib.sha256()
            current_hash.update(pdf_bytes)
            current_hash.update(b"")
            current_hash.update(b"{}")
            current_hash.update(b"{}")
            current_note_hash = hashlib.sha256()
            current_note_hash.update(current_hash.hexdigest().encode("utf-8"))
            current_note_hash.update(b"")
            current_note_hash.update(str(MARKDOWN_FORMAT_VERSION).encode("ascii"))
            state_path = output / ".transcription-state.json"
            state_path.write_text(
                json.dumps(
                    {
                        "Google Drive/Current.pdf": {
                            "input_hash": current_hash.hexdigest(),
                            "note_hash": current_note_hash.hexdigest(),
                            "model": "test-model",
                        },
                        "Google Drive/current.pdf": {
                            "input_hash": "obsolete-case-only-path",
                            "model": "test-model",
                        },
                        "Google Drive/Old Folder/Removed.pdf": {
                            "input_hash": "removed",
                            "model": "test-model",
                        },
                        "reMarkable/Still Here.pdf": {
                            "input_hash": "skipped",
                            "model": "test-model",
                        },
                    }
                ),
                encoding="utf-8",
            )

            processed = transcribe_pdf_sources(
                google_drive,
                remarkable,
                None,
                output,
                "",
                "test-model",
                include_remarkable=False,
            )

            state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(processed, 0)
            self.assertFalse(stale_google_note.exists())
            self.assertFalse(stale_google_assets.exists())
            self.assertTrue(current_note.is_file())
            self.assertTrue((current_assets / "page-001.jpg").is_file())
            self.assertTrue(skipped_note.is_file())
            self.assertTrue((skipped_assets / "page-001.jpg").is_file())
            self.assertNotIn("Google Drive/Old Folder/Removed.pdf", state)
            self.assertNotIn("Google Drive/current.pdf", state)
            self.assertIn("reMarkable/Still Here.pdf", state)

    def test_typed_only_note_is_preserved_when_prior_pdf_was_removed(self):
        """Do not delete a typed-only Markdown file when its old PDF disappears."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            remarkable = root / "reMarkable"
            remarkable.mkdir()
            output = root / "Markdown"
            typed_note = output / "reMarkable" / "Work" / "Note.md"
            typed_note.parent.mkdir(parents=True)
            typed_note.write_text("# Note\n\nTyped content.", encoding="utf-8")
            old_assets = output / "assets" / "reMarkable" / "Work" / "Note"
            old_assets.mkdir(parents=True)
            (old_assets / "page-001.jpg").write_bytes(b"stale image")
            marker = output / ".remarkable-typed-text" / "Work" / "doc-1.typed-only.json"
            marker.parent.mkdir(parents=True)
            marker.write_text(json.dumps({"title": "Note"}), encoding="utf-8")
            state_path = output / ".transcription-state.json"
            state_path.write_text(
                json.dumps(
                    {
                        "reMarkable/Work/Note.pdf": {
                            "input_hash": "old-pdf-hash",
                            "model": "test-model",
                        }
                    }
                ),
                encoding="utf-8",
            )

            transcribe_pdf_sources(
                root / "GoogleDrive",
                remarkable,
                None,
                output,
                "",
                "test-model",
                include_google_drive=False,
            )

            state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertTrue(typed_note.is_file())
            self.assertFalse(old_assets.exists())
            self.assertNotIn("reMarkable/Work/Note.pdf", state)

    def test_cross_folder_same_named_notes_use_their_own_remarks_markdown(self):
        """Scope _obsidian.md lookup by relative folder so same-named notes do not collide."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            remarkable = root / "reMarkable"
            output = root / "Markdown"
            for folder in ("Home", "Work"):
                pdf = remarkable / folder / "Notes.pdf"
                pdf.parent.mkdir(parents=True)
                pdf.write_bytes(f"pdf-{folder}".encode("utf-8"))
                sidecar = output / ".remarkable-typed-text" / folder / "Notes _obsidian.md"
                sidecar.parent.mkdir(parents=True)
                sidecar.write_text(
                    f"---\ntitle: Notes ({folder})\nscrybble_filename: legacy.zip\ntags: [{folder.lower()}]\n---\n\nHighlights from {folder}.",
                    encoding="utf-8",
                )

            with (
                patch(
                    "scripts.transcribe_pdfs._render_pdf_pages",
                    return_value=[root / "page.jpg"],
                ),
                patch("scripts.transcribe_pdfs.GeminiTranscriber") as transcriber,
            ):
                transcriber.return_value.transcribe_page.return_value = "Handwritten."
                processed = transcribe_pdf_sources(
                    root / "GoogleDrive",
                    remarkable,
                    None,
                    output,
                    "test-key",
                    "test-model",
                    include_google_drive=False,
                )

            self.assertEqual(processed, 2)
            home_md = (output / "reMarkable" / "Home" / "Notes.md").read_text(encoding="utf-8")
            work_md = (output / "reMarkable" / "Work" / "Notes.md").read_text(encoding="utf-8")
            self.assertIn("Highlights from Home.", home_md)
            self.assertIn("home", home_md)
            self.assertNotIn("scrybble_filename", home_md)
            self.assertNotIn("Highlights from Work.", home_md)
            self.assertIn("Highlights from Work.", work_md)
            self.assertNotIn("Highlights from Home.", work_md)

    def test_gemini_transcribes_multiple_pages_in_single_batch_request(self):
        """Send up to GEMINI_PAGES_PER_BATCH pages in one API call to multiply throughput."""
        genai_types = types.ModuleType("google.genai.types")
        genai_types.Part = types.SimpleNamespace(
            from_bytes=Mock(side_effect=lambda data, mime_type: f"part:{data.decode()}")
        )
        genai_module = types.ModuleType("google.genai")
        genai_module.types = genai_types
        google_module = types.ModuleType("google")
        google_module.__path__ = []
        google_module.genai = genai_module

        models = Mock()
        models.generate_content.return_value = types.SimpleNamespace(
            text=(
                "<<<PAGE 1>>>\nFirst page text.\n<<<END PAGE 1>>>\n\n"
                "<<<PAGE 2>>>\nSecond page text.\n<<<END PAGE 2>>>"
            )
        )
        transcriber = GeminiTranscriber.__new__(GeminiTranscriber)
        transcriber.client = types.SimpleNamespace(models=models)
        transcriber.model = "test-model"
        transcriber.request_interval_seconds = 0
        transcriber._last_request_started_at = None

        with tempfile.TemporaryDirectory() as temporary:
            p1 = Path(temporary) / "page-001.jpg"
            p2 = Path(temporary) / "page-002.jpg"
            p1.write_bytes(b"img1")
            p2.write_bytes(b"img2")
            with patch.dict(
                sys.modules, {"google": google_module, "google.genai": genai_module}
            ):
                results = transcriber.transcribe_pages(
                    [(1, p1), (2, p2)], "Batch Note", "Google Drive"
                )

        self.assertEqual(models.generate_content.call_count, 1)
        self.assertEqual(results, {1: "First page text.", 2: "Second page text."})

    def test_gemini_batch_falls_back_to_single_page_on_malformed_delimiters(self):
        """Fall back to per-page requests if the model omits batch page markers."""
        genai_types = types.ModuleType("google.genai.types")
        genai_types.Part = types.SimpleNamespace(
            from_bytes=Mock(return_value="image-part")
        )
        genai_module = types.ModuleType("google.genai")
        genai_module.types = genai_types
        google_module = types.ModuleType("google")
        google_module.__path__ = []
        google_module.genai = genai_module

        models = Mock()
        models.generate_content.side_effect = [
            types.SimpleNamespace(text="Unformatted response without markers"),
            types.SimpleNamespace(text="Fallback page 1"),
            types.SimpleNamespace(text="Fallback page 2"),
        ]
        transcriber = GeminiTranscriber.__new__(GeminiTranscriber)
        transcriber.client = types.SimpleNamespace(models=models)
        transcriber.model = "test-model"
        transcriber.request_interval_seconds = 0
        transcriber._last_request_started_at = None

        with tempfile.TemporaryDirectory() as temporary:
            p1 = Path(temporary) / "page-001.jpg"
            p2 = Path(temporary) / "page-002.jpg"
            p1.write_bytes(b"img1")
            p2.write_bytes(b"img2")
            with patch.dict(
                sys.modules, {"google": google_module, "google.genai": genai_module}
            ):
                results = transcriber.transcribe_pages(
                    [(1, p1), (2, p2)], "Batch Note", "Google Drive"
                )

        self.assertEqual(models.generate_content.call_count, 3)
        self.assertEqual(results, {1: "Fallback page 1", 2: "Fallback page 2"})

    @patch("scripts.integrations.gemini.time.sleep")
    def test_empty_batch_response_falls_back_to_single_page_requests(self, _sleep):
        """Fall back to single-page requests when a multi-page batch returns empty."""
        genai_types = types.ModuleType("google.genai.types")
        genai_types.Part = types.SimpleNamespace(
            from_bytes=Mock(return_value="image-part")
        )
        genai_module = types.ModuleType("google.genai")
        genai_module.types = genai_types
        google_module = types.ModuleType("google")
        google_module.__path__ = []
        google_module.genai = genai_module

        models = Mock()
        models.generate_content.side_effect = [
            types.SimpleNamespace(text=""),
            types.SimpleNamespace(text="Single page 1"),
            types.SimpleNamespace(text="Single page 2"),
        ]
        transcriber = GeminiTranscriber.__new__(GeminiTranscriber)
        transcriber.client = types.SimpleNamespace(models=models)
        transcriber.model = "gemini-4-carbon"
        transcriber.request_interval_seconds = 0
        transcriber._last_request_started_at = None
        with tempfile.TemporaryDirectory() as temporary:
            p1 = Path(temporary) / "page-001.jpg"
            p2 = Path(temporary) / "page-002.jpg"
            p1.write_bytes(b"img1")
            p2.write_bytes(b"img2")
            with patch.dict(
                sys.modules, {"google": google_module, "google.genai": genai_module}
            ):
                results = transcriber.transcribe_pages(
                    [(1, p1), (2, p2)], "Batch Note", "Google Drive"
                )

        self.assertEqual(models.generate_content.call_count, 3)
        self.assertEqual(results, {1: "Single page 1", 2: "Single page 2"})

    def test_interleaves_remarkable_and_google_drive_pdfs_across_runs(self):
        """Alternate between sources so rate limits on one do not starve the other."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            google_drive = root / "GoogleDrive"
            remarkable = root / "reMarkable"
            google_drive.mkdir()
            remarkable.mkdir()
            (remarkable / "R1.pdf").write_bytes(b"r1")
            (remarkable / "R2.pdf").write_bytes(b"r2")
            (google_drive / "G1.pdf").write_bytes(b"g1")
            output = root / "Markdown"

            seen_order = []

            def fake_transcribe(_img, _page, title, source):
                seen_order.append((source, title))
                if len(seen_order) == 2:
                    raise TransientGeminiError("quota", 429, defer_remaining=True)
                return f"Text for {title}"

            transcriber = Mock()
            transcriber.transcribe_page.side_effect = fake_transcribe

            with (
                patch(
                    "scripts.transcribe_pdfs._render_pdf_pages",
                    return_value=[root / "page.jpg"],
                ),
                patch("scripts.transcribe_pdfs.GeminiTranscriber", return_value=transcriber),
                patch("scripts.transcribe_pdfs._load_google_drive_metadata", return_value={}),
            ):
                processed = transcribe_pdf_sources(
                    google_drive,
                    remarkable,
                    None,
                    output,
                    "api-key",
                    "test-model",
                )

        # R1 succeeds, then G1 is attempted before R2, so Google Drive is not starved.
        self.assertEqual(processed, 1)
        self.assertEqual(seen_order, [("reMarkable", "R1"), ("Google Drive", "G1")])

    def test_retroactively_upgrades_existing_markdown_without_gemini_calls(self):
        """Rebuild old-format Markdown notes from cached pages without calling Gemini."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            google_drive = root / "GoogleDrive"
            google_drive.mkdir()
            pdf_path = google_drive / "Meeting.pdf"
            pdf_bytes = b"meeting pdf"
            pdf_path.write_bytes(pdf_bytes)
            output = root / "Markdown"
            note_path = output / "Google Drive" / "Meeting.md"
            note_path.parent.mkdir(parents=True)
            note_path.write_text("old v2 markdown", encoding="utf-8")

            pdf_hash = hashlib.sha256(pdf_bytes).hexdigest()
            page_input_hash = hashlib.sha256(
                (pdf_hash + "Google Drive" + "Meeting").encode("utf-8")
            ).hexdigest()
            (output / ".transcription-state.json").write_text(
                json.dumps(
                    {
                        "Google Drive/Meeting.pdf": {
                            "input_hash": "old-v2-input-hash",
                            "page_input_hash": page_input_hash,
                            "note_hash": "old-v2-note-hash",
                            "model": "test-model",
                            "pages": {
                                "1": "# Meeting\n\n# Agenda\n\nFirst item.",
                                "2": "[No readable text on this page.]",
                                "3": "# Action Items\n\n- [ ] Follow up",
                            },
                        }
                    }
                ),
                encoding="utf-8",
            )

            with (
                patch(
                    "scripts.transcribe_pdfs._render_pdf_pages",
                    return_value=[root / "p1.jpg", root / "p2.jpg", root / "p3.jpg"],
                ),
                patch("scripts.transcribe_pdfs.GeminiTranscriber") as transcriber,
            ):
                processed = transcribe_pdf_sources(
                    google_drive,
                    root / "reMarkable",
                    None,
                    output,
                    "",
                    "test-model",
                    include_remarkable=False,
                )

            transcriber.assert_not_called()
            self.assertEqual(processed, 1)
            upgraded = note_path.read_text(encoding="utf-8")
            self.assertNotIn("pdf_sha256", upgraded)
            self.assertNotIn("[!WARNING]", upgraded)
            self.assertNotIn("### Page", upgraded)
            self.assertIn("# Meeting\n\n## Agenda\n\nFirst item.\n\n## Action Items\n\n- [ ] Follow up", upgraded)
            state = json.loads((output / ".transcription-state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["_markdown_format_version"], MARKDOWN_FORMAT_VERSION)

    def test_clean_markdown_body_unwraps_fences_and_normalizes_lists(self):
        """Strip stray outer markdown fences, normalize bullets, and collapse blank lines."""
        raw = "```markdown\n* Item one\n  + Nested\n\n\n\nParagraph\n```"
        self.assertEqual(_clean_markdown_body(raw), "- Item one\n  - Nested\n\nParagraph")

    def test_prompt_includes_previous_page_continuity_when_provided(self):
        """Pass trailing lines from the prior page so lists and sentences continue cleanly."""
        prompt = _build_transcription_prompt(
            2,
            "Notes",
            "Google Drive",
            previous_context="- First item\n  - Sub-item",
        )
        self.assertIn("Formatting continuity (do not repeat this text)", prompt)
        self.assertIn("- First item", prompt)

    def test_remarkable_markdown_includes_iso_created_and_modified_timestamps(self):
        """Extract createdTime and lastModified from Raw/reMarkable into frontmatter."""
        import zipfile

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            raw_rm = root / "Raw" / "reMarkable"
            raw_rm.mkdir(parents=True)
            with zipfile.ZipFile(raw_rm / "Journal.rmdoc", "w") as zf:
                zf.writestr(
                    "doc-1.metadata",
                    json.dumps(
                        {
                            "createdTime": "1700000000000",
                            "lastModified": "1700003600000",
                            "visibleName": "Journal",
                        }
                    ),
                )
            remarkable = root / "reMarkable"
            remarkable.mkdir()
            (remarkable / "Journal.pdf").write_bytes(b"pdf")
            output = root / "Markdown"

            with (
                patch(
                    "scripts.transcribe_pdfs._render_pdf_pages",
                    return_value=[root / "p1.jpg"],
                ),
                patch("scripts.transcribe_pdfs.GeminiTranscriber") as transcriber,
            ):
                transcriber.return_value.transcribe_page.return_value = "Entry."
                transcribe_pdf_sources(
                    root / "GoogleDrive",
                    remarkable,
                    None,
                    output,
                    "api-key",
                    "test-model",
                    include_google_drive=False,
                )

            note = (output / "reMarkable" / "Journal.md").read_text(encoding="utf-8")
            self.assertIn("created: '2023-11-14T22:13:20Z'", note)
            self.assertIn("source_modified: '2023-11-14T23:13:20Z'", note)

    def test_transcription_logs_obscure_personal_note_names(self):
        """Ensure note filenames and folder paths are not printed to public CI logs."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            google_drive = root / "GoogleDrive" / "PrivateFolder"
            google_drive.mkdir(parents=True)
            (google_drive / "Sensitive Diary.pdf").write_bytes(b"pdf")
            output = root / "Markdown"
            log_output = StringIO()

            with (
                patch(
                    "scripts.transcribe_pdfs._render_pdf_pages",
                    return_value=[root / "p1.jpg"],
                ),
                patch("scripts.transcribe_pdfs.GeminiTranscriber") as transcriber,
                redirect_stdout(log_output),
            ):
                transcriber.return_value.transcribe_page.return_value = "Content."
                transcribe_pdf_sources(
                    root / "GoogleDrive",
                    root / "reMarkable",
                    None,
                    output,
                    "api-key",
                    "test-model",
                    include_remarkable=False,
                )

            logs = log_output.getvalue()
            self.assertIn("Transcribed Google Drive [", logs)
            self.assertNotIn("Sensitive Diary", logs)
            self.assertNotIn("PrivateFolder", logs)
            private_log = (output / ".sync.log").read_text(encoding="utf-8")
            self.assertIn("Google Drive/PrivateFolder/Sensitive Diary.pdf", private_log)
            self.assertIn("Transcribed", private_log)

    def test_falls_back_through_model_tiers_and_upgrades_later_when_top_tier_recovers(self):
        """Cycle to fallback model when top tier fails, then upgrade on a later run."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            google_drive = root / "GoogleDrive"
            google_drive.mkdir()
            (google_drive / "Note.pdf").write_bytes(b"pdf-bytes")
            output = root / "Markdown"

            carbon = Mock()
            carbon.transcribe_page.side_effect = TransientGeminiError(
                "quota", 429, defer_remaining=True
            )
            hydrogen = Mock()
            hydrogen.transcribe_page.return_value = "Fallback transcription."

            def fake_factory(_api_key, model_name):
                return carbon if model_name == "gemini-4-carbon" else hydrogen

            with (
                patch(
                    "scripts.transcribe_pdfs._render_pdf_pages",
                    return_value=[root / "p1.jpg"],
                ),
                patch("scripts.transcribe_pdfs.GeminiTranscriber", side_effect=fake_factory),
            ):
                processed_1 = transcribe_pdf_sources(
                    google_drive,
                    root / "reMarkable",
                    None,
                    output,
                    "api-key",
                    "gemini-4-carbon",
                    include_remarkable=False,
                    fallback_models=("gemini-4-hydrogen",),
                )

            self.assertEqual(processed_1, 1)
            note_path = output / "Google Drive" / "Note.md"
            self.assertIn("Fallback transcription.", note_path.read_text(encoding="utf-8"))
            state_1 = json.loads((output / ".transcription-state.json").read_text(encoding="utf-8"))
            self.assertEqual(state_1["Google Drive/Note.pdf"]["model"], "gemini-4-hydrogen")
            self.assertEqual(state_1["_pending_sources"], ["Google Drive"])

            # Next run: top tier (gemini-4-carbon) is healthy again -> upgrades Note.md!
            carbon_recovered = Mock()
            carbon_recovered.transcribe_page.return_value = "Top-tier transcription."

            def fake_factory_2(_api_key, model_name):
                return carbon_recovered if model_name == "gemini-4-carbon" else hydrogen

            with (
                patch(
                    "scripts.transcribe_pdfs._render_pdf_pages",
                    return_value=[root / "p1.jpg"],
                ),
                patch("scripts.transcribe_pdfs.GeminiTranscriber", side_effect=fake_factory_2),
            ):
                processed_2 = transcribe_pdf_sources(
                    google_drive,
                    root / "reMarkable",
                    None,
                    output,
                    "api-key",
                    "gemini-4-carbon",
                    include_remarkable=False,
                    fallback_models=("gemini-4-hydrogen",),
                )

            self.assertEqual(processed_2, 1)
            self.assertIn("Top-tier transcription.", note_path.read_text(encoding="utf-8"))
            state_2 = json.loads((output / ".transcription-state.json").read_text(encoding="utf-8"))
            self.assertEqual(state_2["Google Drive/Note.pdf"]["model"], "gemini-4-carbon")
            self.assertNotIn("_pending_sources", state_2)

    def test_explicit_h1_header_overrides_filename_while_missing_header_uses_filename(self):
        """Use an explicit leading H1 as the document title, falling back to filename."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            google_drive = root / "GoogleDrive"
            google_drive.mkdir()
            (google_drive / "2026-11-30-scan.pdf").write_bytes(b"with-header")
            (google_drive / "Shopping List.pdf").write_bytes(b"no-header")
            output = root / "Markdown"

            transcriber = Mock()
            transcriber.transcribe_page.side_effect = [
                "# Q4 Architecture Review\n\n## Summary\n\nLooks good.",
                "## Groceries\n\n- Milk\n- Eggs",
            ]
            with (
                patch(
                    "scripts.transcribe_pdfs._render_pdf_pages",
                    return_value=[root / "p1.jpg"],
                ),
                patch("scripts.transcribe_pdfs.GeminiTranscriber", return_value=transcriber),
            ):
                transcribe_pdf_sources(
                    google_drive,
                    root / "reMarkable",
                    None,
                    output,
                    "api-key",
                    "test-model",
                    include_remarkable=False,
                )

            overridden = (output / "Google Drive" / "2026-11-30-scan.md").read_text(
                encoding="utf-8"
            )
            fallback = (output / "Google Drive" / "Shopping List.md").read_text(
                encoding="utf-8"
            )
            self.assertIn("title: Q4 Architecture Review", overridden)
            self.assertIn("# Q4 Architecture Review\n\n## Summary\n\nLooks good.", overridden)
            self.assertNotIn("# 2026-11-30-scan", overridden)
            self.assertIn("title: Shopping List", fallback)
            self.assertIn("# Shopping List\n\n## Groceries\n\n- Milk", fallback)

    def test_time_budget_saves_completed_notes_and_defers_remaining_work(self):
        """Stop cleanly at the Gemini time budget so completed notes are published."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            google_drive = root / "GoogleDrive"
            google_drive.mkdir()
            (google_drive / "First.pdf").write_bytes(b"first")
            (google_drive / "Second.pdf").write_bytes(b"second")
            output = root / "Markdown"

            transcriber = Mock()
            transcriber.transcribe_page.return_value = "First note transcribed."
            with (
                patch.dict(os.environ, {"GEMINI_MAX_RUNTIME_SECONDS": "10"}),
                patch(
                    "scripts.transcribe_pdfs.time.monotonic",
                    side_effect=[0.0, 1.0, 2.0, 11.0],
                ),
                patch(
                    "scripts.transcribe_pdfs._render_pdf_pages",
                    return_value=[root / "p1.jpg"],
                ),
                patch("scripts.transcribe_pdfs.GeminiTranscriber", return_value=transcriber),
            ):
                processed = transcribe_pdf_sources(
                    google_drive,
                    root / "reMarkable",
                    None,
                    output,
                    "api-key",
                    "test-model",
                    include_remarkable=False,
                )

            self.assertEqual(processed, 1)
            self.assertTrue((output / "Google Drive" / "First.md").is_file())
            self.assertFalse((output / "Google Drive" / "Second.md").exists())
            state = json.loads((output / ".transcription-state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["_pending_sources"], ["Google Drive"])

    def test_request_budget_and_checkpoint_callback_cap_spend_and_save_progress(self):
        """Cap API requests per run and invoke mid-run checkpoints every N notes."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            google_drive = root / "GoogleDrive"
            google_drive.mkdir()
            for name in ("A.pdf", "B.pdf", "C.pdf"):
                (google_drive / name).write_bytes(name.encode("utf-8"))
            output = root / "Markdown"

            transcriber = Mock()
            transcriber.transcribe_page.side_effect = ["Note A", "Note B", "Note C"]
            checkpoints: list[int] = []
            with (
                patch.dict(
                    os.environ,
                    {
                        "GEMINI_MAX_REQUESTS_PER_RUN": "2",
                        "GEMINI_CHECKPOINT_NOTES": "1",
                    },
                ),
                patch(
                    "scripts.transcribe_pdfs._render_pdf_pages",
                    return_value=[root / "p1.jpg"],
                ),
                patch("scripts.transcribe_pdfs.GeminiTranscriber", return_value=transcriber),
            ):
                processed = transcribe_pdf_sources(
                    google_drive,
                    root / "reMarkable",
                    None,
                    output,
                    "api-key",
                    "test-model",
                    include_remarkable=False,
                    checkpoint_callback=lambda: checkpoints.append(1),
                )

            self.assertEqual(processed, 2)
            self.assertEqual(len(checkpoints), 2)
            state = json.loads((output / ".transcription-state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["_pending_sources"], ["Google Drive"])

    def test_daily_request_budget_stops_across_scheduled_runs(self):
        """Enforce a daily UTC request cap across separate runs via persisted state."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            google_drive = root / "GoogleDrive"
            google_drive.mkdir()
            for name in ("A.pdf", "B.pdf", "C.pdf"):
                (google_drive / name).write_bytes(name.encode("utf-8"))
            output = root / "Markdown"

            transcriber = Mock()
            transcriber.transcribe_page.side_effect = ["Note A", "Note B", "Note C"]
            with (
                patch.dict(
                    os.environ,
                    {
                        "GEMINI_MAX_REQUESTS_PER_RUN": "20",
                        "GEMINI_MAX_REQUESTS_PER_DAY": "2",
                    },
                ),
                patch(
                    "scripts.transcribe_pdfs._render_pdf_pages",
                    return_value=[root / "p1.jpg"],
                ),
                patch("scripts.transcribe_pdfs.GeminiTranscriber", return_value=transcriber),
            ):
                first_run = transcribe_pdf_sources(
                    google_drive,
                    root / "reMarkable",
                    None,
                    output,
                    "api-key",
                    "test-model",
                    include_remarkable=False,
                )
                second_run = transcribe_pdf_sources(
                    google_drive,
                    root / "reMarkable",
                    None,
                    output,
                    "api-key",
                    "test-model",
                    include_remarkable=False,
                )

            self.assertEqual(first_run, 2)
            self.assertEqual(second_run, 0)
            self.assertEqual(transcriber.transcribe_page.call_count, 2)
            state = json.loads((output / ".transcription-state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["_daily_requests"]["count"], 2)
            self.assertEqual(state["_pending_sources"], ["Google Drive"])

    def test_credit_exhaustion_402_defers_gracefully_without_crashing(self):
        """Save completed work and exit cleanly when Gemini prepayment credits are depleted."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            google_drive = root / "GoogleDrive"
            google_drive.mkdir()
            (google_drive / "Note.pdf").write_bytes(b"note")
            output = root / "Markdown"

            class CreditError(RuntimeError):
                status_code = 402

            transcriber = Mock()
            transcriber.transcribe_page.side_effect = CreditError(
                "402 RESOURCE_EXHAUSTED: Your prepayment credits are depleted."
            )
            with (
                patch(
                    "scripts.transcribe_pdfs._render_pdf_pages",
                    return_value=[root / "p1.jpg"],
                ),
                patch("scripts.transcribe_pdfs.GeminiTranscriber", return_value=transcriber),
            ):
                processed = transcribe_pdf_sources(
                    google_drive,
                    root / "reMarkable",
                    None,
                    output,
                    "api-key",
                    "gemini-4-carbon",
                    include_remarkable=False,
                    fallback_models=("gemini-4-hydrogen",),
                )

            self.assertEqual(processed, 0)
            self.assertEqual(transcriber.transcribe_page.call_count, 1)
            state = json.loads((output / ".transcription-state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["_pending_sources"], ["Google Drive"])

    def test_empty_single_page_across_all_tiers_records_blank_and_completes_note(self):
        """Treat a blank/unreadable page as empty once all tiers return empty."""
        from scripts.integrations.gemini import EmptyGeminiResponseError

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            google_drive = root / "GoogleDrive"
            google_drive.mkdir()
            (google_drive / "Note.pdf").write_bytes(b"note")
            output = root / "Markdown"

            primary = Mock()
            primary.transcribe_page.side_effect = [
                "First page.",
                EmptyGeminiResponseError("empty p2"),
            ]
            fallback = Mock()
            fallback.transcribe_page.side_effect = [
                "First page.",
                EmptyGeminiResponseError("empty p2"),
            ]
            with (
                patch(
                    "scripts.transcribe_pdfs._render_pdf_pages",
                    return_value=[root / "p1.jpg", root / "p2.jpg"],
                ),
                patch(
                    "scripts.transcribe_pdfs.GeminiTranscriber",
                    side_effect=[primary, fallback],
                ),
            ):
                processed = transcribe_pdf_sources(
                    google_drive,
                    root / "reMarkable",
                    None,
                    output,
                    "api-key",
                    "gemini-4-carbon",
                    include_remarkable=False,
                    fallback_models=("gemini-4-hydrogen",),
                )

            self.assertEqual(processed, 1)
            note = (output / "Google Drive" / "Note.md").read_text(encoding="utf-8")
            self.assertIn("First page.", note)


if __name__ == "__main__":
    unittest.main()