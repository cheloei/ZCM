"""Core file aggregation and output-splitting logic.

Priority order (highest to lowest) for every configurable field:
    1. CLI flags  (``--target``, ``--ignore``, ``--no-mind-map``, ...)
    2. Config file fields  (``zcm.config.json``)
    3. Built-in defaults  (``ZcmConfig`` dataclass)

This means ``zcm combine --no-mind-map`` always wins over
``"draw_mind_map": true`` in the config file. Each override parameter
on :func:`run_combine` defaults to ``None`` to make "not passed" (keep
the config value) distinguishable from "passed as False" (force off).

Output policy:
    All outputs are written inside a dedicated output folder located
    **next to the config file** when one exists (``config_path.parent``),
    and in the current working directory otherwise.
      * When ``split_output`` is True: files are grouped into sequential
        ``part_01.txt``, ``part_02.txt``, ... batches of size
        ``files_per_part``, accompanied by a ``parts.txt`` manifest.
      * When ``split_output`` is False: all files are merged into a
        single ``combined.txt`` inside the output folder.

Pruning policy:
    Ignored directories and the output folder itself are removed from
    ``dirnames`` **in place** during the walk, so ``os.walk`` never
    descends into them.
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

from zcm.config import (
    CONFIG_FILENAME,
    PARTS_MANIFEST_FILENAME,
    ZcmConfig,
    resolve_config_path,
    resolve_root,
)
from zcm.gitignore import ensure_gitignore_entry
from zcm.matcher import is_ignored_dir, is_ignored_file, matches_target
from zcm.mindmap import build_tree

SINGLE_OUTPUT_FILENAME = "combined.txt"


@dataclass
class CombineResult:
    """Summary returned by :func:`combine`."""

    output_folder: Path
    files_added: int
    parts_written: int
    manifest_path: Path | None


def _is_always_excluded_file(name: str) -> bool:
    """Return True for files that must never appear in the output."""
    return name == CONFIG_FILENAME


def _is_always_excluded_dir(name: str, config: ZcmConfig) -> bool:
    """Return True for directories that must never be walked."""
    return name == config.output_dir


def collect_files(root: Path, config: ZcmConfig) -> list[Path]:
    """Walk ``root`` and return every file matching the target patterns.

    Ignored directories and the output directory are pruned in place so
    ``os.walk`` never enters them — this is the critical performance
    optimisation and prevents circular inclusion of previous outputs.
    """
    collected: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        # Prune ignored dirs and the output folder IN PLACE.
        dirnames[:] = [
            d for d in dirnames
            if not _is_always_excluded_dir(d, config)
            and not is_ignored_dir(d, config.ignore)
        ]
        for fname in filenames:
            if _is_always_excluded_file(fname):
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


def _clean_previous_outputs(target_dir: Path) -> None:
    """Remove stale generated files from ``target_dir`` before writing.

    Only removes files owned by ZCombine (``part_*.txt``, ``parts.txt``,
    ``combined.txt``) so unrelated user files are left untouched.
    """
    if not target_dir.exists():
        return
    for pattern in ("part_*.txt", PARTS_MANIFEST_FILENAME, SINGLE_OUTPUT_FILENAME):
        for stale in target_dir.glob(pattern):
            if stale.is_file():
                try:
                    stale.unlink()
                except OSError:
                    pass


def _render_file_block(rel_path: str, lines: list[str]) -> list[str]:
    """Format a single file's header and content lines."""
    return [f'===== File: "{rel_path}" =====', *lines, "", ""]


def _write_parts_manifest(
    target_dir: Path,
    part_entries: list[tuple[str, list[str]]],
    total_files: int,
    files_per_part: int,
) -> Path:
    """Write ``parts.txt`` indexing every part file and its source files.

    Args:
        target_dir:     Output folder where ``parts.txt`` is written.
        part_entries:   Ordered list of ``(part_filename, [rel_paths])``.
        total_files:    Total number of source files across all parts.
        files_per_part: Configured batch size per part.

    Returns:
        Path to the written manifest file.
    """
    lines: list[str] = [
        "===== ZCombine Parts Manifest =====",
        f"Total files    : {total_files}",
        f"Total parts    : {len(part_entries)}",
        f"Files per part : {files_per_part}",
        "",
    ]
    for part_name, rel_paths in part_entries:
        lines.append(f"[{part_name}] ({len(rel_paths)} files)")
        for rel in rel_paths:
            lines.append(f"  - {rel}")
        lines.append("")

    manifest_path = target_dir / PARTS_MANIFEST_FILENAME
    manifest_path.write_text("\n".join(lines), encoding="utf-8")
    return manifest_path


def combine(root: Path, config: ZcmConfig, base_output_dir: Path) -> CombineResult:
    """Run the merge and write outputs into ``base_output_dir / config.output_dir``.

    Args:
        root:            Directory to scan (resolved to an absolute path).
        config:          Active configuration.
        base_output_dir: Parent directory where the output folder is created.

    Returns:
        A :class:`CombineResult` describing what was written.
    """
    root = root.resolve()
    target_dir = (base_output_dir.resolve() / config.output_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    _clean_previous_outputs(target_dir)

    # Read and filter all matching files upfront so unreadable or empty
    # files do not skew part batch sizes.
    files = collect_files(root, config)
    loaded_files: list[tuple[str, list[str]]] = []
    for fpath in files:
        lines = read_and_clean(fpath, config.strip_empty_lines)
        if not lines:
            continue
        # Relative POSIX-style path, so the output is stable across platforms.
        rel = fpath.resolve().relative_to(root).as_posix()
        loaded_files.append((rel, lines))

    mind_map_block: list[str] = []
    if config.draw_mind_map:
        mind_map_block = [
            "===== Project Structure =====",
            build_tree(root, config),
            "",
        ]

    # --- Mode 1: Single combined file inside the output folder ---------
    if not config.split_output:
        content: list[str] = list(mind_map_block)
        for rel, lines in loaded_files:
            content.extend(_render_file_block(rel, lines))
        (target_dir / SINGLE_OUTPUT_FILENAME).write_text(
            "\n".join(content), encoding="utf-8"
        )
        return CombineResult(
            output_folder=target_dir,
            files_added=len(loaded_files),
            parts_written=1,
            manifest_path=None,
        )

    # --- Mode 2: Split into sequential part files + parts.txt ----------
    batch_size = max(1, config.files_per_part)
    chunks: list[list[tuple[str, list[str]]]] = [
        loaded_files[i:i + batch_size]
        for i in range(0, len(loaded_files), batch_size)
    ]

    # Handle empty match sets gracefully by still emitting part_01.txt
    # (with the optional project tree) and an empty manifest.
    if not chunks:
        chunks = [[]]

    # Zero-pad part numbers (minimum 2 digits) for clean lexicographical sorting.
    pad_width = max(2, len(str(len(chunks))))
    part_entries: list[tuple[str, list[str]]] = []

    for idx, chunk in enumerate(chunks, start=1):
        part_name = f"part_{idx:0{pad_width}d}.txt"
        part_lines: list[str] = []

        # Prepend the project tree only to the first part to avoid duplication.
        if idx == 1 and mind_map_block:
            part_lines.extend(mind_map_block)

        rel_paths: list[str] = []
        for rel, lines in chunk:
            part_lines.extend(_render_file_block(rel, lines))
            rel_paths.append(rel)

        (target_dir / part_name).write_text("\n".join(part_lines), encoding="utf-8")
        part_entries.append((part_name, rel_paths))

    manifest_path = _write_parts_manifest(
        target_dir=target_dir,
        part_entries=part_entries,
        total_files=len(loaded_files),
        files_per_part=batch_size,
    )

    return CombineResult(
        output_folder=target_dir,
        files_added=len(loaded_files),
        parts_written=len(chunks),
        manifest_path=manifest_path,
    )


def _print_effective_config(
    config: ZcmConfig,
    config_file: Path,
    root_dir: Path,
    base_output_dir: Path,
    overrides: dict[str, bool],
) -> None:
    """Print the resolved configuration to stdout.

    Used by ``--show-config``. Each field is tagged ``[CLI]`` or
    ``[config]`` so the user can verify at a glance that CLI overrides
    won over the config file.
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
    print(f"Output folder : {base_output_dir / config.output_dir}")
    print()
    print(f"  root              = {config.root!r}  {source('root')}")
    print(f"  target            = {config.target!r}  {source('target')}")
    print(f"  ignore            = {config.ignore!r}  {source('ignore')}")
    print(f"  output_dir        = {config.output_dir!r}  {source('output_dir')}")
    print(f"  split_output      = {config.split_output!r}  {source('split_output')}")
    print(f"  files_per_part    = {config.files_per_part!r}  {source('files_per_part')}")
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
    output_dir_override: str | None = None,
    split_output_override: bool | None = None,
    files_per_part_override: int | None = None,
    strip_empty_lines_override: bool | None = None,
    draw_mind_map_override: bool | None = None,
    git_ignore_override: bool | None = None,
    show_config: bool = False,
) -> int:
    """CLI entry point for ``zcm combine``."""
    explicit_config = config_path is not None
    config_file = resolve_config_path(config_path)

    # ----- Step 1: establish a baseline config -------------------------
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
        has_override = any(v is not None for v in (
            target_override, ignore_override, output_dir_override,
            split_output_override, files_per_part_override,
            strip_empty_lines_override, draw_mind_map_override,
            git_ignore_override,
        ))
        if not has_override and not show_config:
            print("[*] No config file found — using built-in defaults.")
            print("    Pass --target / --ignore / ... to customize, or")
            print("    run `zcm init` to create a starter zcm.config.json.")

    # ----- Step 2: apply command-line overrides ------------------------
    overrides: dict[str, bool] = {
        "root": root_override is not None,
        "target": target_override is not None,
        "ignore": ignore_override is not None,
        "output_dir": output_dir_override is not None,
        "split_output": split_output_override is not None,
        "files_per_part": files_per_part_override is not None,
        "strip_empty_lines": strip_empty_lines_override is not None,
        "draw_mind_map": draw_mind_map_override is not None,
        "git_ignore": git_ignore_override is not None,
    }
    if target_override is not None:
        config.target = list(target_override)
    if ignore_override is not None:
        config.ignore = list(ignore_override)
    if output_dir_override is not None:
        config.output_dir = output_dir_override.strip().rstrip("/\\") or config.output_dir
    if split_output_override is not None:
        config.split_output = split_output_override
    if files_per_part_override is not None:
        if files_per_part_override < 1:
            print("[!] --files-per-part must be an integer >= 1.", file=sys.stderr)
            return 1
        config.files_per_part = files_per_part_override
    if strip_empty_lines_override is not None:
        config.strip_empty_lines = strip_empty_lines_override
    if draw_mind_map_override is not None:
        config.draw_mind_map = draw_mind_map_override
    if git_ignore_override is not None:
        config.git_ignore = git_ignore_override

    # ----- Step 3: resolve the scan root -------------------------------
    if root_override is not None:
        root_dir = root_override.resolve()
    else:
        root_dir = resolve_root(config, config_file)
    if not root_dir.is_dir():
        print(f"[!] Root directory does not exist: {root_dir}", file=sys.stderr)
        return 1

    base_output_dir = config_file.parent.resolve()

    # ----- Step 4: --show-config short-circuit -------------------------
    if show_config:
        _print_effective_config(config, config_file, root_dir, base_output_dir, overrides)
        return 0

    # ----- Step 5: run the merge ---------------------------------------
    config_label = str(config_file) if config_file.exists() else "(none — defaults + CLI)"
    print(f"ZCombine v2 — config        : {config_label}")
    print(f"ZCombine v2 — scan root     : {root_dir}")
    print(f"ZCombine v2 — output folder : {base_output_dir / config.output_dir}")
    try:
        result = combine(root_dir, config, base_output_dir)
    except Exception as exc:
        print(f"[!] Combine failed: {exc}", file=sys.stderr)
        return 1

    if config.git_ignore:
        # Append with a trailing slash so git ignores the entire output folder.
        ensure_gitignore_entry(base_output_dir, f"{config.output_dir}/")

    print(f"[+] Added files   : {result.files_added}")
    print(f"[+] Output folder : {result.output_folder}")
    if result.manifest_path is not None:
        print(f"[+] Parts written : {result.parts_written}")
        print(f"[+] Manifest file : {result.manifest_path.name}")
    else:
        print(f"[+] Output file   : {SINGLE_OUTPUT_FILENAME}")
    return 0
