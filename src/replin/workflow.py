"""Shared 'source -> manifest' logic used by the CLI and the hosted API."""

from __future__ import annotations

from pathlib import Path

from .models import ServerManifest
from .parser import MANIFEST_CANDIDATES, ManifestError, ManifestParser
from .source import ResolvedSource, SourceError, looks_like_command, resolve_source, run_setup


def load_manifest(
    source: str,
    manifest_file: str | Path | None = None,
    allow_live: bool = True,
    timeout: float = 15.0,
    cache_dir: str | Path | None = None,
    do_setup: bool = False,
) -> tuple[ServerManifest, ResolvedSource | None]:
    """Build a manifest from any supported source.

    Order: explicit manifest file; a manifest .json / a directory holding replin.manifest.json;
    a live command string ('npx -y pkg'); otherwise resolve_source (GitHub URL, owner/repo,
    local repo, npm:/pypi: spec), discover the launch command and handshake with from_live.
    Returns the manifest and the ResolvedSource (None when no discovery was needed).
    """
    if manifest_file:
        return ManifestParser.from_file(manifest_file), None
    path = Path(source).expanduser()
    if (
        path.is_file()
        and path.suffix == ".json"
        and path.name not in ("mcp.json", ".mcp.json", "server.json", "package.json")
    ):
        return ManifestParser.from_file(path), None
    if path.is_dir() and any((path / c).is_file() for c in MANIFEST_CANDIDATES):
        return ManifestParser.resolve(str(path)), None
    if not allow_live:
        raise ManifestError("Live server sources are disabled; supply a manifest file.")
    if looks_like_command(source):
        return ManifestParser.resolve(source, timeout=timeout), None

    try:
        resolved = resolve_source(source, cache_dir=cache_dir)
        launch = resolved.launch
        if do_setup and launch.setup:
            run_setup(launch)
    except SourceError as exc:
        raise ManifestError(str(exc)) from exc
    try:
        manifest = ManifestParser.from_live(
            launch.command, launch.args, launch.env, timeout=timeout, cwd=launch.cwd
        )
    except ManifestError as exc:
        hint = "; ".join(launch.notes)
        raise ManifestError(f"{exc}" + (f" ({hint})" if hint else "")) from exc
    if not manifest.description and launch.description:
        manifest.description = launch.description
    return manifest, resolved
