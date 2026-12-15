"""Target names shared by the parser, bundler, sandbox and CLI."""

from __future__ import annotations

# Canonical bundle targets. 'grok' is an extra on top of the four primary targets.
PRIMARY_TARGETS: tuple[str, ...] = ("android_shell", "ios_shell", "claude_desktop", "generic_mcp")
TARGETS: tuple[str, ...] = (*PRIMARY_TARGETS, "grok")

ALIASES: dict[str, str] = {
    "android": "android_shell",
    "ios": "ios_shell",
    "claude": "claude_desktop",
    "mcp": "generic_mcp",
    "generic": "generic_mcp",
}


def normalize_target(target: str) -> str:
    """Map aliases such as 'android' to canonical target names; raise ValueError if unknown."""
    canonical = ALIASES.get(target, target)
    if canonical not in TARGETS:
        raise ValueError(
            f"Unknown target {target!r}; expected one of {[*TARGETS, *sorted(ALIASES)]}"
        )
    return canonical
