"""reMarkable Cloud download and incremental Remarks rendering operations."""

from __future__ import annotations

import json
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Mapping

if __package__ and __package__.startswith("scripts."):
    from ..common import read_json_dict, safe_component, write_json_atomic
    from ..prepare_remarkable import (
        discover_remarkable_documents,
        document_content_sha256,
        prepare_remarkable,
        remarkable_document_paths,
        split_remarkable_documents,
        stage_selected_documents,
    )
    from ..publish_remarkable_pdfs import publish_fallback_pdfs
    from ..remarkable_source_hash import source_has_changed
else:
    from common import read_json_dict, safe_component, write_json_atomic
    from prepare_remarkable import (
        discover_remarkable_documents,
        document_content_sha256,
        prepare_remarkable,
        remarkable_document_paths,
        split_remarkable_documents,
        stage_selected_documents,
    )
    from publish_remarkable_pdfs import publish_fallback_pdfs
    from remarkable_source_hash import source_has_changed


RMAPI_REPOSITORY = "https://github.com/ddvk/rmapi.git"
RMAPI_REVISION = "aa60dac8a8dbb1b4eb6a25f2caf2f3daea573373"
REMARKS_REPOSITORY = "https://github.com/Scrybbling-together/remarks.git"
REMARKS_REVISION = "2b0caff897bb0d6dda57f6dc1b0e2fb08f73f051"
# The upstream flake lock pins GLIBC 2.42, but current rm-lines-sys needs 2.43+.
REMARKS_NIXPKGS_REVISION = "78cc855faf4382e44b781c23bf9f456b924ef0e2"
RENDER_STATE_FILENAME = ".remarkable-render-state.json"

_DEVICE_PROFILE_ALIASES = {
    "PAPER_PRO": "PAPER_PRO",
    "RMPP": "PAPER_PRO",
    "PAPER_PRO_MOVE": "PAPER_PRO_MOVE",
    "RMPPM": "PAPER_PRO_MOVE",
    "MOVE": "PAPER_PRO_MOVE",
    "PAPER_PURE": "PAPER_PURE",
    "RMPPURE": "PAPER_PURE",
    "PURE": "PAPER_PURE",
    "RM2": "PAPER_PURE",
}


def normalize_device_profile(value: str) -> str:
    """Resolve a readable device name or rmc device code to a supported profile."""
    normalized = re.sub(r"[^A-Z0-9]+", "_", value.strip().upper()).strip("_")
    if normalized not in _DEVICE_PROFILE_ALIASES:
        raise ValueError(
            f"Unsupported reMarkable device {value!r}; use Paper Pro, "
            "Paper Pro Move, or Paper Pure."
        )
    return _DEVICE_PROFILE_ALIASES[normalized]


def device_settings(environment: Mapping[str, str]) -> tuple[str, dict[str, str]]:
    """Read an optional document-ID map and default renderer device profile."""
    default_device = normalize_device_profile(
        environment.get("REMARKABLE_DEFAULT_DEVICE") or "Paper Pro"
    )
    raw_map = environment.get("REMARKABLE_DEVICE_MAP", "").strip()
    if not raw_map:
        return default_device, {}
    try:
        device_map = json.loads(raw_map)
    except json.JSONDecodeError as exc:
        raise ValueError(
            "REMARKABLE_DEVICE_MAP must be a JSON object mapping document IDs "
            "to device names."
        ) from exc
    if not isinstance(device_map, dict) or any(
        not isinstance(document_id, str)
        or not document_id.strip()
        or not isinstance(device, str)
        for document_id, device in device_map.items()
    ):
        raise ValueError(
            "REMARKABLE_DEVICE_MAP must be a JSON object mapping document IDs "
            "to device names."
        )
    return default_device, {
        document_id: normalize_device_profile(device)
        for document_id, device in device_map.items()
    }


def prepare_rmapi(
    runner_temp: Path,
    environment: Mapping[str, str],
    run: Callable,
) -> tuple[Path, Path]:
    """Build rmapi if needed and create its private runner-local auth file."""
    source_directory = runner_temp / "rmapi-source"
    executable = runner_temp / "rmapi"
    if executable.is_file():
        print("Using cached rmapi executable.")
    else:
        if source_directory.exists():
            shutil.rmtree(source_directory)
        run(["git", "init", str(source_directory)])
        run(["git", "-C", str(source_directory), "remote", "add", "origin", RMAPI_REPOSITORY])
        run(
            [
                "git",
                "-C",
                str(source_directory),
                "fetch",
                "--depth=1",
                "origin",
                RMAPI_REVISION,
            ]
        )
        run(
            ["git", "-C", str(source_directory), "checkout", "--detach", "FETCH_HEAD"]
        )
        run(["go", "build", "-o", str(executable), "."], cwd=source_directory)

    config_file = runner_temp / ".rmapi"
    config_content = environment.get("RMAPI_CONFIG_YAML", "")
    if config_content.strip():
        import yaml

        try:
            config = yaml.safe_load(config_content)
        except yaml.YAMLError as error:
            raise ValueError("RMAPI_CONFIG_YAML must contain valid YAML.") from error
        if not isinstance(config, dict):
            raise ValueError("RMAPI_CONFIG_YAML must be a YAML mapping.")
        config.pop("usertoken", None)
        device_token = environment.get("RMAPI_DEVICE_TOKEN", "").strip()
        if device_token:
            config["devicetoken"] = device_token
        config_file.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    else:
        device_token = environment.get("RMAPI_DEVICE_TOKEN", "")
        if not device_token.strip():
            raise ValueError(
                "Missing rmapi credentials; provide RMAPI_CONFIG_YAML or RMAPI_DEVICE_TOKEN."
            )
        config_file.write_text(f"devicetoken: {device_token}\n", encoding="utf-8")
    config_file.chmod(stat.S_IRUSR | stat.S_IWUSR)
    return executable, config_file


def sync_source(
    repository_root: Path,
    executable: Path,
    config_file: Path,
    environment: Mapping[str, str],
    run: Callable,
) -> bool:
    """Incrementally update the restored raw archive with reMarkable changes."""
    archive_root = repository_root / "Raw"
    archive_root.mkdir(parents=True, exist_ok=True)
    destination = archive_root / "reMarkable"
    destination.mkdir(parents=True, exist_ok=True)
    process_environment = dict(environment)
    process_environment["RMAPI_CONFIG"] = str(config_file)
    run(
        [
            str(executable),
            "-ni",
            "mget",
            "-o",
            str(destination),
            "-i",
            "/",
        ],
        env=process_environment,
        capture_output=True,
        text=True,
    )
    changed = source_has_changed(
        destination,
        archive_root / ".remarkable-source-state.json",
    )
    print(f"reMarkable source changed: {str(changed).lower()}")
    return changed


def configure_remarks_fontconfig(source_directory: Path) -> None:
    """Point the Remarks container at the bundled RMC fonts and a real config."""
    flake_path = source_directory / "flake.nix"
    flake = flake_path.read_text(encoding="utf-8")
    fontconfig_setting = 'Env = [ "FONTCONFIG_FILE=${remarksFontconfig}" ];'
    if fontconfig_setting in flake:
        return

    build_anchor = "        dockerBinary = pkgs.dockerTools.buildImage {"
    docker_config = '''          config = {
            Entrypoint = [ "${remarksBin}/bin/remarks" ];
          };'''
    updated_docker_config = '''          config = {
            Env = [ "FONTCONFIG_FILE=${remarksFontconfig}" ];
            Entrypoint = [ "${remarksBin}/bin/remarks" ];
          };'''
    if flake.count(build_anchor) != 1 or flake.count(docker_config) != 1:
        raise RuntimeError(
            "The pinned Remarks flake layout changed; cannot configure its "
            "bundled fontconfig safely."
        )

    fontconfig_definition = '''        remarksFontconfig = pkgs.makeFontsConf {
          fontDirectories = [
            "${pythonSet.rmc}/${python.sitePackages}/rmc/assets/fonts"
          ];
        };

'''
    flake = flake.replace(build_anchor, fontconfig_definition + build_anchor, 1)
    flake = flake.replace(docker_config, updated_docker_config, 1)
    flake_path.write_text(flake, encoding="utf-8")


def _load_remarks_image(image_archive: Path, run: Callable) -> str:
    """Load a saved Remarks image and return the tag reported by Docker."""
    load_result = run(
        ["docker", "load", "--input", str(image_archive)],
        capture_output=True,
        text=True,
    )
    image = next(
        (
            line.removeprefix("Loaded image: ")
            for line in load_result.stdout.splitlines()
            if line.startswith("Loaded image: remarks-bin:")
        ),
        None,
    )
    if image is None:
        raise RuntimeError("Docker did not report loading the expected Remarks image.")
    return image


def _ensure_remarks_image(
    runner_temp: Path,
    run: Callable,
    configure_fontconfig: Callable = configure_remarks_fontconfig,
    write_github_environment: Callable | None = None,
) -> tuple[str, str]:
    """Load the cached Remarks Docker image or build it with Nix, returning (image, python_bin)."""
    image_archive = runner_temp / "remarks-image.tar"
    image = None
    if image_archive.is_file():
        try:
            image = _load_remarks_image(image_archive, run)
            print(f"Loaded cached Remarks Docker image {image}.")
        except (subprocess.CalledProcessError, RuntimeError) as error:
            print(
                f"Warning: cached Remarks image could not be loaded ({error}); rebuilding."
            )
            image_archive.unlink(missing_ok=True)

    if image is None:
        remarks_source = runner_temp / "remarks-source"
        if remarks_source.exists():
            shutil.rmtree(remarks_source)
        run(
            [
                "git",
                "clone",
                "--filter=blob:none",
                REMARKS_REPOSITORY,
                str(remarks_source),
            ]
        )
        run(["git", "-C", str(remarks_source), "checkout", REMARKS_REVISION])
        configure_fontconfig(remarks_source)
        run(
            [
                "nix",
                "build",
                "--override-input",
                "nixpkgs",
                f"github:NixOS/nixpkgs/{REMARKS_NIXPKGS_REVISION}",
                ".#dockerBin",
            ],
            cwd=remarks_source,
        )
        image = _load_remarks_image(remarks_source / "result", run)
        try:
            run(["docker", "save", "--output", str(image_archive), image])
        except subprocess.CalledProcessError as error:
            print(
                f"Warning: could not save the Remarks image for later runs ({error}).",
                file=sys.stderr,
            )
        else:
            if write_github_environment is not None:
                write_github_environment({"REMARKS_IMAGE_CACHE_READY": True})
        print(f"Loaded Remarks Docker image {image}.")

    inspect_result = run(
        [
            "docker",
            "inspect",
            "--format",
            "{{json .Config.Entrypoint}}",
            image,
        ],
        capture_output=True,
        text=True,
    )
    try:
        image_entrypoint = json.loads(inspect_result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError("Could not inspect the Remarks image entrypoint.") from exc
    if not isinstance(image_entrypoint, list) or not image_entrypoint:
        raise RuntimeError("Remarks image does not declare an executable entrypoint.")
    python_entrypoint = str(PurePosixPath(image_entrypoint[0]).with_name("python"))
    return image, python_entrypoint


def _prune_empty_parents(path: Path, stop_at: Path) -> None:
    """Remove empty directories upward until stop_at is reached."""
    parent = path.parent
    while parent != stop_at and parent.is_dir() and not parent.is_symlink():
        try:
            parent.rmdir()
        except OSError:
            break
        parent = parent.parent


def _unlink_within(root: Path, relative_posix: str | None) -> None:
    """Safely delete a relative file under root and prune empty parent folders."""
    if not relative_posix or "\\" in relative_posix or ":" in relative_posix:
        return
    rel = PurePosixPath(relative_posix)
    if rel.is_absolute() or any(part in {"", ".", ".."} for part in rel.parts):
        return
    if not root.is_dir():
        return
    target = root.joinpath(*rel.parts)
    try:
        target.resolve().relative_to(root.resolve())
    except ValueError:
        return
    if target.is_file() and not target.is_symlink():
        target.unlink()
        _prune_empty_parents(target, root)


def _remove_document_outputs(repository_root: Path, doc_state: Mapping[str, Any]) -> None:
    """Delete previously published PDF, typed-only Markdown, and sidecars for one doc."""
    _unlink_within(repository_root / "reMarkable", doc_state.get("pdf_path"))
    _unlink_within(
        repository_root / "Markdown" / "reMarkable",
        doc_state.get("typed_note_path"),
    )
    sidecar_root = repository_root / "Markdown" / ".remarkable-typed-text"
    for sidecar in doc_state.get("sidecars", ()):
        if isinstance(sidecar, str):
            _unlink_within(sidecar_root, sidecar)


def _outputs_are_intact(repository_root: Path, doc_state: Mapping[str, Any]) -> bool:
    """Return True if all recorded outputs for a cached document still exist on disk."""
    pdf_path = doc_state.get("pdf_path")
    typed_note_path = doc_state.get("typed_note_path")
    if pdf_path:
        if not (repository_root / "reMarkable" / pdf_path).is_file():
            return False
    elif typed_note_path:
        if not (repository_root / "Markdown" / "reMarkable" / typed_note_path).is_file():
            return False
    elif not doc_state.get("empty_output", False):
        return False

    sidecar_root = repository_root / "Markdown" / ".remarkable-typed-text"
    for sidecar in doc_state.get("sidecars", ()):
        if not isinstance(sidecar, str) or not (sidecar_root / sidecar).is_file():
            return False
    return True


def _collect_doc_render_record(
    doc_output_root: Path,
    sha256: str,
    device: str,
    logical_parent: str,
    seen_archives: tuple[str, ...],
) -> dict[str, Any]:
    """Inspect files emitted by Remarks for one document and build its cache entry."""
    pdf_path: str | None = None
    typed_note_path: str | None = None
    typed_only = False
    sidecars: list[str] = []

    if doc_output_root.is_dir():
        for marker in sorted(doc_output_root.rglob("*.typed-only.json")):
            typed_only = True
            payload = read_json_dict(marker)
            title = safe_component(
                str(payload.get("title") or marker.name.removesuffix(".typed-only.json"))
            )
            rel_parent = marker.relative_to(doc_output_root).parent
            typed_note_path = (rel_parent / f"{title}.md").as_posix()
            sidecars.append(marker.relative_to(doc_output_root).as_posix())

        for pattern in ("*.typed-text.json", "*.md"):
            for item in sorted(doc_output_root.rglob(pattern)):
                if item.is_file():
                    sidecars.append(item.relative_to(doc_output_root).as_posix())

        for pdf in sorted(doc_output_root.rglob("*")):
            if not pdf.is_file() or pdf.suffix.casefold() != ".pdf":
                continue
            name = pdf.name
            if name.casefold().endswith(" _remarks.pdf"):
                suffix = " _remarks.pdf"
            elif name.casefold().endswith("_remarks.pdf"):
                suffix = "_remarks.pdf"
            else:
                continue
            target_name = name[: -len(suffix)] + ".pdf"
            pdf_path = pdf.relative_to(doc_output_root).with_name(target_name).as_posix()

    return {
        "sha256": sha256,
        "device": device,
        "logical_parent": logical_parent,
        "typed_only": typed_only,
        "pdf_path": pdf_path,
        "typed_note_path": typed_note_path,
        "sidecars": sorted(set(sidecars)),
        "empty_output": pdf_path is None and typed_note_path is None,
        "seen_archives": list(seen_archives),
    }


def render_incremental(
    repository_root: Path,
    runner_temp: Path,
    environment: Mapping[str, str],
    render_version: int,
    run: Callable,
    configure_fontconfig: Callable = configure_remarks_fontconfig,
    write_github_environment: Callable | None = None,
) -> int:
    """Incrementally render only new, modified, moved, or profile-changed documents.

    Deduplicates moved/renamed archives in Raw/reMarkable by document UUID and executes
    all changed documents inside a single Remarks Docker container invocation.
    """
    raw_remarkable = repository_root / "Raw" / "reMarkable"
    pdf_dir = repository_root / "reMarkable"
    markdown_dir = repository_root / "Markdown"
    state_path = markdown_dir / RENDER_STATE_FILENAME

    prev_state = read_json_dict(state_path)
    prev_docs_raw = prev_state.get("documents")
    bootstrap_clean = (
        prev_state.get("version") != render_version
        or not isinstance(prev_docs_raw, dict)
    )
    if bootstrap_clean:
        if pdf_dir.exists():
            shutil.rmtree(pdf_dir)
        sidecar_dir = markdown_dir / ".remarkable-typed-text"
        if sidecar_dir.exists():
            shutil.rmtree(sidecar_dir)
        prev_docs: dict[str, Any] = {}
    else:
        prev_docs = prev_docs_raw

    pdf_dir.mkdir(parents=True, exist_ok=True)
    markdown_dir.mkdir(parents=True, exist_ok=True)

    discovered = discover_remarkable_documents(raw_remarkable, prev_docs)
    for stale_id in sorted(set(prev_docs) - set(discovered)):
        old_entry = prev_docs.get(stale_id)
        if isinstance(old_entry, Mapping):
            _remove_document_outputs(repository_root, old_entry)

    if not discovered:
        write_json_atomic(state_path, {"version": render_version, "documents": {}})
        print("No reMarkable documents found to render.")
        return 0

    default_device, device_map = device_settings(environment)
    changed_docs = []
    next_docs: dict[str, Any] = {}

    for doc_id, doc in discovered.items():
        sha256 = document_content_sha256(raw_remarkable, doc)
        device = device_map.get(doc_id, default_device)
        logical_parent = doc.logical_path.parent.as_posix()
        prev_entry = prev_docs.get(doc_id)
        if (
            isinstance(prev_entry, Mapping)
            and prev_entry.get("sha256") == sha256
            and prev_entry.get("device") == device
            and prev_entry.get("logical_parent") == logical_parent
            and _outputs_are_intact(repository_root, prev_entry)
        ):
            reused = dict(prev_entry)
            reused["seen_archives"] = list(doc.seen_archives)
            next_docs[doc_id] = reused
            continue

        if isinstance(prev_entry, Mapping):
            _remove_document_outputs(repository_root, prev_entry)
        changed_docs.append((doc, sha256, device, logical_parent))

    reused_count = len(discovered) - len(changed_docs)
    if not changed_docs:
        write_json_atomic(state_path, {"version": render_version, "documents": next_docs})
        print(
            f"All {reused_count} reMarkable document(s) already rendered; skipping Remarks."
        )
        return 0

    staging_root = Path(
        tempfile.mkdtemp(prefix="remarks-staging-", dir=runner_temp)
    )
    batch_output_root = Path(
        tempfile.mkdtemp(prefix="remarks-batch-out-", dir=runner_temp)
    )
    try:
        stage_selected_documents(
            raw_remarkable,
            [item[0] for item in changed_docs],
            staging_root,
        )
        image, python_entrypoint = _ensure_remarks_image(
            runner_temp,
            run,
            configure_fontconfig=configure_fontconfig,
            write_github_environment=write_github_environment,
        )
        jobs = []
        for doc, _sha256, device, logical_parent in changed_docs:
            out_path = PurePosixPath("/out") / doc.document_id
            if logical_parent != ".":
                out_path = out_path.joinpath(*PurePosixPath(logical_parent).parts)
            jobs.append(
                {
                    "input_dir": f"/in/{doc.document_id}",
                    "output_dir": out_path.as_posix(),
                    "device": device,
                }
            )
        manifest_path = staging_root / "batch.json"
        manifest_path.write_text(json.dumps(jobs, indent=2), encoding="utf-8")

        renderer_script = repository_root / "scripts" / "remarks_renderer.py"
        run(
            [
                "docker",
                "run",
                "--rm",
                "--entrypoint",
                python_entrypoint,
                "--env",
                "XDG_CACHE_HOME=/tmp/.cache",
                "--volume",
                f"{renderer_script}:/remarks_renderer.py:ro",
                "--volume",
                f"{staging_root}:/in:ro",
                "--volume",
                f"{batch_output_root}:/out",
                image,
                "/remarks_renderer.py",
                "--batch",
                "/in/batch.json",
            ]
        )

        for doc, sha256, device, logical_parent in changed_docs:
            doc_out = batch_output_root / doc.document_id
            publish_fallback_pdfs(
                doc_out,
                pdf_dir,
                markdown_dir,
                overwrite_pdfs=True,
            )
            next_docs[doc.document_id] = _collect_doc_render_record(
                doc_out,
                sha256,
                device,
                logical_parent,
                doc.seen_archives,
            )
    finally:
        shutil.rmtree(staging_root, ignore_errors=True)
        shutil.rmtree(batch_output_root, ignore_errors=True)

    write_json_atomic(state_path, {"version": render_version, "documents": next_docs})
    print(
        f"Rendered {len(changed_docs)} changed reMarkable document(s) "
        f"(reused {reused_count} unchanged)."
    )
    return len(changed_docs)


def render(
    repository_root: Path,
    runner_temp: Path,
    environment: Mapping[str, str],
    input_directory: Path,
    output_directory: Path,
    run: Callable,
    configure_fontconfig: Callable = configure_remarks_fontconfig,
    write_github_environment: Callable | None = None,
) -> None:
    """Unpack Raw/reMarkable into input_directory and batch-render into output_directory."""
    raw_remarkable = repository_root / "Raw" / "reMarkable"
    if raw_remarkable.is_dir():
        prepare_remarkable(raw_remarkable, input_directory)
    output_directory.mkdir(parents=True, exist_ok=True)
    if not any(path.is_file() for path in input_directory.rglob("*")):
        print("No unpacked reMarkable files to process.")
        return
    if not any(input_directory.glob("*.metadata")):
        raise RuntimeError(
            "Prepared reMarkable input has no root-level .metadata files. "
            "Remarks requires the raw Xochitl file layout; verify that the "
            "downloaded .rmdoc archives contain their document metadata."
        )

    document_input_root = Path(
        tempfile.mkdtemp(prefix="remarks-documents-", dir=runner_temp)
    )
    try:
        document_directories = split_remarkable_documents(
            input_directory, document_input_root
        )
        source_document_paths = remarkable_document_paths(raw_remarkable)
        image, python_entrypoint = _ensure_remarks_image(
            runner_temp,
            run,
            configure_fontconfig=configure_fontconfig,
            write_github_environment=write_github_environment,
        )
        default_device, device_map = device_settings(environment)
        jobs = []
        for document_directory in document_directories:
            device = device_map.get(document_directory.name, default_device)
            source_document_path = source_document_paths.get(document_directory.name)
            output_path = PurePosixPath("/out")
            if source_document_path is not None and source_document_path.parent.as_posix() != ".":
                output_path = output_path.joinpath(
                    *PurePosixPath(source_document_path.parent.as_posix()).parts
                )
            jobs.append(
                {
                    "input_dir": f"/in/{document_directory.name}",
                    "output_dir": output_path.as_posix(),
                    "device": device,
                }
            )
        manifest_path = document_input_root / "batch.json"
        manifest_path.write_text(json.dumps(jobs, indent=2), encoding="utf-8")
        renderer_script = repository_root / "scripts" / "remarks_renderer.py"
        run(
            [
                "docker",
                "run",
                "--rm",
                "--entrypoint",
                python_entrypoint,
                "--env",
                "XDG_CACHE_HOME=/tmp/.cache",
                "--volume",
                f"{renderer_script}:/remarks_renderer.py:ro",
                "--volume",
                f"{document_input_root}:/in:ro",
                "--volume",
                f"{output_directory}:/out",
                image,
                "/remarks_renderer.py",
                "--batch",
                "/in/batch.json",
            ]
        )
    finally:
        shutil.rmtree(document_input_root, ignore_errors=True)
