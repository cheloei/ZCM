"""Core file aggregation logic.

Priority order (highest to lowest) for every configurable field:
    1. CLI flags  (``--target``, ``--ignore``, ``--no-mind-map``, ...)
    2. Config file fields  (``zcm.config.json``)
    3. Built-in defaults  (``ZcmConfig`` dataclass)

This means ``zcm combine --no-mind-map`` always wins over
``"draw_mind_map": true`` in the config file. Each override parameter
on :func:`run_combine` defaults to ``None`` to make "not passed" (keep
the config value) distinguishable from "passed as False" (force off).

Output policy:
    The merged output is written **next to the config file** when one
    exists (``config_path.parent``), and in the current working
    directory otherwise. This lets ``root`` point to a subfolder
    (e.g. ``./src``) while the output stays at project level, where
    the user ran ``zcm combine``.

Pruning policy:
    Ignored directories are removed from ``dirnames`` **in place**
    during the walk, so ``os.walk`` never descends into them. This is
    what keeps performance reasonable on projects with large
    ``node_modules`` trees.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from zcm.config import (
    CONFIG_FILENAME, ZcmConfig, resolve_config_path, resolve_root,
)
from zcm.matcher import is_ignored_dir, is_ignored_file, matches_target
from zcm.mindmap import build_tree
from zcm.gitignore import ensure_gitignore_entry


def _is_always_excluded(name: str, config: ZcmConfig) -> bool:
    """Return True for files that must never appear in the output.

    Regardless of the target patterns, we never include the config file
    or the output file — doing so would be circular and confusing.
    """
    return name in (config.output_file, CONFIG_FILENAME)


def collect_files(root: Path, config: ZcmConfig) -> list[Path]:
    """Walk ``root`` and return every file matching the target patterns.

    Ignored directories are pruned in place so ``os.walk`` never enters
    them — this is the critical performance optimisation.
    """
    collected: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        # Prune ignored dirs IN PLACE so os.walk never enters them.
        dirnames[:] = [d for d in dirnames if not is_ignored_dir(d, config.ignore)]
        for fname in filenames:
            if _is_always_excluded(fname, config):
                continue
            if is_ignored_file(fname, config.ignore):
                continue
            fpath = Path(dirpath) / fname
            if matches_target(fpath, config.target):
                collected.append(fpath)
    return sorted(collected)


def read_and_clean(path: Path, strip_empty: bool) -> list[str] | None:
    """Read a file and return its lines, optionally stripping blank ones.

    Returns None if the file cannot be read or contains nothing usable.
    Decoding uses ``errors="replace"`` so a stray binary blob does not
    crash the whole run.
    """
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    lines = text.splitlines()
    if strip_empty:
        lines = [ln for ln in lines if ln.strip()]
    return lines or None


def combine(root: Path, config: ZcmConfig, output_dir: Path) -> int:
    """Run the merge.

    Args:
        root:       Directory to scan (resolved to an absolute path).
        config:     Active configuration.
        output_dir: Where the merged file is written.

    Returns:
        The number of files added to the output.
    """
    root = root.resolve()
    output_dir = output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    files = collect_files(root, config)
    output_path = output_dir / config.output_file

    parts: list[str] = []
    added = 0

    # Optional project tree at the very top.
    if config.draw_mind_map:
        parts.append("===== Project Structure =====")
        parts.append(build_tree(root, config))
        parts.append("")

    for fpath in files:
        lines = read_and_clean(fpath, config.strip_empty_lines)
        if not lines:
            continue
        # Relative POSIX-style path, so the output is stable across
        # platforms.
        rel = fpath.resolve().relative_to(root).as_posix()
        parts.append(f'===== File: "{rel}" =====')
        parts.extend(lines)
        parts.append("")
        parts.append("")
        added += 1

    output_path.write_text("\n".join(parts), encoding="utf-8")
    return added


def _print_effective_config(
    config: ZcmConfig,
    config_file: Path,
    root_dir: Path,
    output_dir: Path,
    overrides: dict[str, bool],
) -> None:
    """Print the resolved configuration to stdout.

    Used by ``--show-config``. Each field is tagged ``[CLI]`` or
    ``[config]`` so the user can verify at a glance that CLI overrides
    won over the config file. Note that "config" here means "the value
    came from the config file OR from the built-in defaults" — the
    specific source doesn't matter for the priority check.
    """
    def source(field: str) -> str:
        return "[CLI]" if overrides.get(field) else "[config]"

    if config_file.exists():
        config_src = f"{config_file} (loaded)"
    else:
        config_src = "(none — using built-in defaults + CLI overrides)"

    print("ZCombine — effective configuration")
    print("=" * 60)
    print(f"Config source : {config_src}")
    print(f"Scan root     : {root_dir}")
    print(f"Output dir    : {output_dir}")
    print()
    print(f"  root              = {config.root!r}  {source('root')}")
    print(f"  target            = {config.target!r}  {source('target')}")
    print(f"  ignore            = {config.ignore!r}  {source('ignore')}")
    print(f"  output_file       = {config.output_file!r}  {source('output_file')}")
    print(f"  strip_empty_lines = {config.strip_empty_lines!r}  {source('strip_empty_lines')}")
    print(f"  draw_mind_map     = {config.draw_mind_map!r}  {source('draw_mind_map')}")
    print(f"  git_ignore        = {config.git_ignore!r}  {source('git_ignore')}")
    print()
    print("[CLI]    = value supplied on the command line (highest priority)")
    print("[config] = value from the config file or the built-in defaults")


def run_combine(
    config_path: Path | None = None,
    root_override: Path | None = None,
    target_override: list[str] | None = None,
    ignore_override: list[str] | None = None,
    output_file_override: str | None = None,
    strip_empty_lines_override: bool | None = None,
    draw_mind_map_override: bool | None = None,
    git_ignore_override: bool | None = None,
    show_config: bool = False,
) -> int:
    """CLI entry point for ``zcm combine``.

    The config file is optional. When it exists, it is loaded as a
    baseline and any command-line overrides are applied on top. When
    it is absent, the built-in defaults act as the baseline — so the
    command is fully usable without ever creating a config file.

    Priority order (see module docstring for the full explanation):
        1. CLI flags (the ``*_override`` parameters)
        2. config file fields
        3. built-in defaults

    Resolution order for the scan root:
        1. --root flag (highest priority)
        2. config.root (relative to the config file's folder)
        3. the config file's folder (fallback)

    Output policy:
        The merged output is written next to the config file when one
        exists, otherwise in the current working directory.
    """
    explicit_config = config_path is not None
    config_file = resolve_config_path(config_path)

    # ----- Step 1: establish a baseline config -------------------------
    #
    # The default path (./zcm.config.json) is allowed to be missing —
    # that is the CLI-only mode. An explicitly-passed --config path is
    # not: the user named a specific file, so a missing one is an error.
    if config_file.exists():
        try:
            config = ZcmConfig.load(config_file)
        except Exception as exc:
            print(f"[!] Failed to read config: {exc}", file=sys.stderr)
            return 1
    elif explicit_config:
        print(f"[!] Config not found: {config_file}", file=sys.stderr)
        return 1
    else:
        config = ZcmConfig()
        # Only announce the fallback when no overrides were supplied,
        # otherwise the note is just noise for intentional CLI-only
        # usage.
        has_override = any(v is not None for v in (
            target_override, ignore_override, output_file_override,
            strip_empty_lines_override, draw_mind_map_override,
            git_ignore_override,
        ))
        if not has_override and not show_config:
            print("[*] No config file found — using built-in defaults.")
            print("    Pass --target / --ignore / ... to customize, or")
            print("    run `zcm init` to create a starter zcm.config.json.")

    # ----- Step 2: apply command-line overrides ------------------------
    #
    # This is the priority mechanism. ``None`` means "not passed on the
    # command line", so the config/default value is kept. Anything else
    # (including False for the boolean toggles) wins over the config.
    #
    # Track which fields were overridden so --show-config can label them.
    overrides: dict[str, bool] = {
        "root": root_override is not None,
        "target": target_override is not None,
        "ignore": ignore_override is not None,
        "output_file": output_file_override is not None,
        "strip_empty_lines": strip_empty_lines_override is not None,
        "draw_mind_map": draw_mind_map_override is not None,
        "git_ignore": git_ignore_override is not None,
    }
    if target_override is not None:
        config.target = list(target_override)
    if ignore_override is not None:
        config.ignore = list(ignore_override)
    if output_file_override is not None:
        config.output_file = output_file_override
    if strip_empty_lines_override is not None:
        config.strip_empty_lines = strip_empty_lines_override
    if draw_mind_map_override is not None:
        config.draw_mind_map = draw_mind_map_override
    if git_ignore_override is not None:
        config.git_ignore = git_ignore_override
    # ``root`` is resolved below so that --show-config can display the
    # effective scan directory, not just the raw config string.

    # ----- Step 3: resolve the scan root -------------------------------
    if root_override is not None:
        root_dir = root_override.resolve()
    else:
        root_dir = resolve_root(config, config_file)

    if not root_dir.is_dir():
        print(f"[!] Root directory does not exist: {root_dir}", file=sys.stderr)
        return 1

    # Output lives next to the config file when one exists, otherwise
    # in the cwd. When the default path is used, ``config_file.parent``
    # is already the cwd, so this branch is mostly for clarity.
    output_dir = config_file.parent.resolve()

    # ----- Step 4: --show-config short-circuit -------------------------
    if show_config:
        _print_effective_config(config, config_file, root_dir, output_dir, overrides)
        return 0

    # ----- Step 5: run the merge ---------------------------------------
    config_label = str(config_file) if config_file.exists() else "(none — defaults + CLI)"
    print(f"ZCombine v2 — config     : {config_label}")
    print(f"ZCombine v2 — scan root  : {root_dir}")
    print(f"ZCombine v2 — output dir : {output_dir}")

    try:
        added = combine(root_dir, config, output_dir)
    except Exception as exc:
        print(f"[!] Combine failed: {exc}", file=sys.stderr)
        return 1

    if config.git_ignore:
        # The .gitignore lives in the same folder as the output.
        ensure_gitignore_entry(output_dir, config.output_file)

    print(f"[+] Added files : {added}")
    print(f"[+] Output file : {config.output_file}")
    return 0