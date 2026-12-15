"""Typer command-line interface: convert, build, detect, inspect, serve."""

import json
from pathlib import Path

import typer
from rich.console import Console

from . import __version__

app = typer.Typer(
    help="Replin (repo and plugin): convert any MCP server into an AI-client plugin.",
    no_args_is_help=True,
    add_completion=False,
)
console = Console(highlight=False)
err_console = Console(stderr=True, highlight=False)

TARGET_HELP = "auto | android_shell | ios_shell | claude_desktop | generic_mcp | grok | all"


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


def _android_devices(detected: list | None) -> list[dict]:
    from .detect import detect_targets

    for d in detected if detected is not None else detect_targets():
        if d.target == "android_shell":
            return d.devices
    return []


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
    install: bool,
    setup: bool,
    cache_dir: Path | None,
) -> None:
    from .bundler import Bundler
    from .detect import detect_targets
    from .install import install_android
    from .parser import ManifestError
    from .pipeline import Pipeline, PipelineError
    from .source import SourceError
    from .targets import TARGETS, normalize_target
    from .workflow import load_manifest

    detected = None
    try:
        if target == "auto":
            detected = detect_targets()
            targets = [d.target for d in detected]
            for d in detected:
                console.print(f"[cyan]detected[/cyan] {d.target}: {d.reason}")
        elif target == "all":
            targets = list(TARGETS)
        else:
            targets = [normalize_target(target)]
    except ValueError as exc:
        err_console.print(f"[red]error:[/red] {exc}")
        raise typer.Exit(2) from exc

    try:
        manifest, resolved = load_manifest(
            source, manifest_file, timeout=timeout, cache_dir=cache_dir, do_setup=setup
        )
        entry_command = entry_args = None
        if resolved is not None:
            launch = resolved.launch
            console.print(
                f"[cyan]source[/cyan] {resolved.kind} via {launch.via}: "
                f"{launch.command} {' '.join(launch.args)}"
            )
            entry_command, entry_args = launch.portable_command, launch.portable_args
            if bundle is None and resolved.path is not None:
                bundle = "python"  # package a checked-out repo automatically
            project = project or resolved.path
        if bundle == "none":
            bundle = None

        bundler = Bundler()
        pipeline = Pipeline()
        for t in targets:
            payload = None
            if bundle:
                platform_tag = None
                if t == "android_shell":
                    devices = _android_devices(detected) if detected is not None else []
                    platform_tag = (devices[0].get("pip_platform") or None) if devices else None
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
                    entry_command=entry_command,
                    entry_args=entry_args,
                    platform=platform_tag,
                )
            path = bundler.bundle(manifest, t, out, payload)
            extra = (
                f", payload {payload.archive.name} sha256={payload.sha256[:12]}" if payload else ""
            )
            console.print(f"[green]ok[/green] {t}: {path} ({manifest.tool_count} tools{extra})")
            if install and t == "android_shell":
                if payload is None:
                    console.print("[yellow]--install needs a payload; use --bundle python[/yellow]")
                    continue
                devices = _android_devices(detected)
                if not devices:
                    console.print("[yellow]--install: no adb device detected, skipping[/yellow]")
                for res in install_android(payload.archive, devices):
                    color = "green" if res.ok else "yellow"
                    console.print(f"[{color}]install[/{color}] {res.serial}: {res.message}")
    except (ManifestError, PipelineError, SourceError, ValueError) as exc:
        err_console.print(f"[red]error:[/red] {exc}")
        raise typer.Exit(1) from exc


@app.command()
def convert(
    source: str = typer.Argument(
        ...,
        help="GitHub URL, owner/repo, local path, npm:<pkg>, pypi:<pkg>, manifest .json, "
        "or a live server command.",
    ),
    target_arg: str | None = typer.Argument(None, metavar="[TARGET]", help="Same as --target."),
    target: str = typer.Option("auto", "--target", "-t", help=TARGET_HELP),
    out: Path = typer.Option(Path("dist"), "--out", "-o", help="Output directory."),
    manifest_file: Path | None = typer.Option(
        None, "--manifest-file", "-m", help="Use this static manifest instead of probing."
    ),
    timeout: float = typer.Option(15.0, help="Handshake timeout (seconds) for live servers."),
    bundle: str | None = typer.Option(
        None, "--bundle", help="Build a runnable payload: python | binary | none."
    ),
    project: Path | None = typer.Option(None, help="Project dir to vendor (python payload)."),
    requirement: list[str] = typer.Option([], "--requirement", "-r", help="pip requirement."),
    requirements_file: Path | None = typer.Option(None, help="requirements.txt to vendor."),
    binary: Path | None = typer.Option(None, help="Prebuilt binary (binary payload)."),
    python_version: str | None = typer.Option(None, help="Target Python version for pip."),
    download_only: bool = typer.Option(False, help="Use 'pip download' (wheels) not install."),
    install: bool = typer.Option(
        False, "--install", help="adb-push the payload to Android devices."
    ),
    setup: bool = typer.Option(
        False, "--setup", help="Run discovered setup commands (npm install, docker build ...)."
    ),
    cache_dir: Path | None = typer.Option(None, help="Where GitHub sources are cloned."),
) -> None:
    """Detect the device, resolve SOURCE, handshake with it, package and bundle per target."""
    _run(
        source,
        target_arg or target,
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
        install,
        setup,
        cache_dir,
    )


@app.command()
def build(
    source: str = typer.Argument(..., help="Same sources as 'convert'."),
    target_arg: str | None = typer.Argument(None, metavar="[TARGET]", help="Same as --target."),
    target: str = typer.Option("auto", "--target", "-t", help=TARGET_HELP),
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
    install: bool = typer.Option(
        False, "--install", help="adb-push the payload to Android devices."
    ),
    setup: bool = typer.Option(False, "--setup", help="Run discovered setup commands."),
    cache_dir: Path | None = typer.Option(None, help="Where GitHub sources are cloned."),
) -> None:
    """Build a headless payload (zip/tar.gz) and bundle it for TARGET."""
    _run(
        source,
        target_arg or target,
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
        install,
        setup,
        cache_dir,
    )


@app.command()
def detect(
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """Show which plugin targets fit this machine and why."""
    from .detect import detect_targets, host_info

    detected = detect_targets()
    if as_json:
        typer.echo(json.dumps({"host": host_info(), "targets": [d.to_dict() for d in detected]}))
        return
    host = host_info()
    console.print(f"host: {host['os']} {host['release']} ({host['machine']})")
    for d in detected:
        console.print(f"[green]{d.target}[/green]: {d.reason}")


@app.command(name="inspect")
def inspect_cmd(
    source: str = typer.Argument(..., help="Any source 'convert' accepts."),
    manifest_file: Path | None = typer.Option(None, "--manifest-file", "-m"),
    timeout: float = typer.Option(15.0, help="Handshake timeout in seconds."),
    cache_dir: Path | None = typer.Option(None, help="Where GitHub sources are cloned."),
) -> None:
    """Handshake with a server and print its manifest as JSON."""
    from .parser import ManifestError
    from .workflow import load_manifest

    try:
        manifest, _ = load_manifest(source, manifest_file, timeout=timeout, cache_dir=cache_dir)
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
