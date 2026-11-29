"""reMarkable Cloud download and Remarks rendering operations."""

from __future__ import annotations

import json
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath
from typing import Callable, Mapping

if __package__ and __package__.startswith("scripts."):
    from ..prepare_remarkable import (
        remarkable_document_paths,
        split_remarkable_documents,
    )
else:
    from prepare_remarkable import remarkable_document_paths, split_remarkable_documents


RMAPI_REPOSITORY = "https://github.com/ddvk/rmapi.git"
RMAPI_REVISION = "aa60dac8a8dbb1b4eb6a25f2caf2f3daea573373"
REMARKS_REPOSITORY = "https://github.com/Scrybbling-together/remarks.git"
REMARKS_REVISION = "2b0caff897bb0d6dda57f6dc1b0e2fb08f73f051"
# The upstream flake lock pins GLIBC 2.42, but current rm-lines-sys needs 2.43+.
REMARKS_NIXPKGS_REVISION = "78cc855faf4382e44b781c23bf9f456b924ef0e2"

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
    run_script: Callable,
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
    )
    changed = (
        run_script(
            "remarkable_source_hash.py",
            "Raw/reMarkable",
            "Raw/.remarkable-source-state.json",
            capture_output=True,
        )
        == "true"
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


def render(
    repository_root: Path,
    runner_temp: Path,
    environment: Mapping[str, str],
    input_directory: Path,
    output_directory: Path,
    run: Callable,
    run_script: Callable,
    configure_fontconfig: Callable = configure_remarks_fontconfig,
    write_github_environment: Callable | None = None,
) -> None:
    """Prepare and run the pinned Remarks container against changed documents."""
    run_script("prepare_remarkable.py", "Raw/reMarkable", str(input_directory))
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
    document_directories = split_remarkable_documents(
        input_directory, document_input_root
    )
    source_document_paths = remarkable_document_paths(
        repository_root / "Raw" / "reMarkable"
    )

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
    renderer_script = repository_root / "scripts" / "remarks_renderer.py"
    default_device, device_map = device_settings(environment)
    for document_directory in document_directories:
        device = device_map.get(document_directory.name, default_device)
        source_document_path = source_document_paths.get(document_directory.name)
        output_path = PurePosixPath("/out")
        if source_document_path is not None:
            output_path = output_path.joinpath(
                *PurePosixPath(source_document_path.parent.as_posix()).parts
            )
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
                f"{document_directory}:/in",
                "--volume",
                f"{output_directory}:/out",
                image,
                "/remarks_renderer.py",
                "/in",
                output_path.as_posix(),
                device,
            ]
        )