"""Typer command-line interface: convert, build, inspect, serve."""

from pathlib import Path

import typer
from rich.console import Console

from . import __version__

app = typer.Typer(
    help="Replin (repo and plugin): convert any MCP server into an AI-client plugin.",
    no_args_is_help=True,
    add_completion=False,
)
console = Console()
err_console = Console(stderr=True)


def _version(value: bool) -> None:
    if value:
        typer.echo(f"replin {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: bool = typer.Option(
        False, "--version", callback=_version, is_eager=True, help="Show version and exit."
    ),
) -> None:
    """Replin command line."""


def _run(
    source: str,
    target: str,
    out: Path,
    manifest_file: Path | None,
    timeout: float,
    bundle: str | None,
    project: Path | None,
    requirements: list[str],
    requirements_file: Path | None,
    binary: Path | None,
    python_version: str | None,
    download_only: bool,
) -> None:
    from .bundler import Bundler
    from .parser import ManifestError, ManifestParser
    from .pipeline import Pipeline, PipelineError
    from .targets import TARGETS, normalize_target

    try:
        targets = list(TARGETS) if target == "all" else [normalize_target(target)]
    except ValueError as exc:
        err_console.print(f"[red]error:[/red] {exc}")
        raise typer.Exit(2) from exc
    try:
        manifest = ManifestParser.resolve(source, manifest_file, timeout=timeout)
        bundler = Bundler()
        pipeline = Pipeline()
        for t in targets:
            payload = None
            if bundle:
                payload = pipeline.build(
                    manifest,
                    t,
                    out,
                    mode=bundle,
                    project=project,
                    requirements=requirements,
                    requirements_file=requirements_file,
                    binary=binary,
                    python_version=python_version,
                    download_only=download_only,
                )
            path = bundler.bundle(manifest, t, out, payload)
            extra = (
                f", payload {payload.archive.name} sha256={payload.sha256[:12]}" if payload else ""
            )
            console.print(f"[green]ok[/green] {t}: {path} ({manifest.tool_count} tools{extra})")
    except (ManifestError, PipelineError, ValueError) as exc:
        err_console.print(f"[red]error:[/red] {exc}")
        raise typer.Exit(1) from exc


@app.command()
def convert(
    source: str = typer.Argument(
        ..., help="Manifest .json, repo directory containing one, or a live server command."
    ),
    target: str = typer.Argument(
        ..., help="android_shell | ios_shell | claude_desktop | generic_mcp | grok | all"
    ),
    out: Path = typer.Option(Path("dist"), "--out", "-o", help="Output directory."),
    manifest_file: Path | None = typer.Option(
        None, "--manifest-file", "-m", help="Use this static manifest instead of probing."
    ),
    timeout: float = typer.Option(15.0, help="Handshake timeout (seconds) for live servers."),
    bundle: str | None = typer.Option(
        None, "--bundle", help="Also build a runnable payload: 'python' or 'binary'."
    ),
    project: Path | None = typer.Option(None, help="Project dir to vendor (python payload)."),
    requirement: list[str] = typer.Option([], "--requirement", "-r", help="pip requirement."),
    requirements_file: Path | None = typer.Option(None, help="requirements.txt to vendor."),
    binary: Path | None = typer.Option(None, help="Prebuilt binary (binary payload)."),
    python_version: str | None = typer.Option(None, help="Target Python version for pip."),
    download_only: bool = typer.Option(False, help="Use 'pip download' (wheels) not install."),
) -> None:
    """Parse SOURCE into a manifest, then bundle it for TARGET."""
    _run(
        source,
        target,
        out,
        manifest_file,
        timeout,
        bundle,
        project,
        requirement,
        requirements_file,
        binary,
        python_version,
        download_only,
    )


@app.command()
def build(
    source: str = typer.Argument(..., help="Manifest .json, repo dir, or live server command."),
    target: str = typer.Argument(..., help="Target name, or 'all'."),
    mode: str = typer.Option("python", "--mode", help="Payload flavour: 'python' or 'binary'."),
    out: Path = typer.Option(Path("dist"), "--out", "-o", help="Output directory."),
    manifest_file: Path | None = typer.Option(None, "--manifest-file", "-m"),
    timeout: float = typer.Option(15.0, help="Handshake timeout for live servers."),
    project: Path | None = typer.Option(None, help="Project dir to vendor (python payload)."),
    requirement: list[str] = typer.Option([], "--requirement", "-r", help="pip requirement."),
    requirements_file: Path | None = typer.Option(None, help="requirements.txt to vendor."),
    binary: Path | None = typer.Option(None, help="Prebuilt binary (binary payload)."),
    python_version: str | None = typer.Option(None, help="Target Python version for pip."),
    download_only: bool = typer.Option(False, help="Use 'pip download' (wheels) not install."),
) -> None:
    """Build a headless payload (zip/tar.gz) and bundle it for TARGET."""
    _run(
        source,
        target,
        out,
        manifest_file,
        timeout,
        mode,
        project,
        requirement,
        requirements_file,
        binary,
        python_version,
        download_only,
    )


@app.command(name="inspect")
def inspect_cmd(
    source: str = typer.Argument(..., help="Live server command, manifest .json, or repo dir."),
    manifest_file: Path | None = typer.Option(None, "--manifest-file", "-m"),
    timeout: float = typer.Option(15.0, help="Handshake timeout in seconds."),
) -> None:
    """Handshake with a server and print its manifest as JSON."""
    from .parser import ManifestError, ManifestParser

    try:
        manifest = ManifestParser.resolve(source, manifest_file, timeout=timeout)
    except ManifestError as exc:
        err_console.print(f"[red]error:[/red] {exc}")
        raise typer.Exit(1) from exc
    console.print_json(manifest.model_dump_json())


@app.command()
def serve(
    host: str = typer.Option("127.0.0.1", help="Bind address."),
    port: int = typer.Option(8787, help="Bind port."),
    allow_live: bool = typer.Option(
        False, "--allow-live", help="UNSAFE: let API callers run arbitrary server commands."
    ),
    output_root: Path = typer.Option(Path("dist"), help="Directory API outputs are confined to."),
) -> None:
    """Run the hosted builder API (POST /convert)."""
    from .server import serve as run_server

    console.print(f"Replin builder API on http://{host}:{port}  (POST /convert)")
    run_server(host, port, allow_live=allow_live, output_root=output_root)


if __name__ == "__main__":  # pragma: no cover
    app()
