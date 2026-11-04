"""Command-line interface for ZCombine.

Responsibilities:
  * Define the argparse tree (``init``, ``setup``, ``combine``).
  * Provide human-readable help text.
  * Dispatch to the appropriate handler module lazily, so that
    importing this module never pulls in the GUI or the combiner
    unless they are actually needed.
"""
from __future__ import annotations

import sys
from argparse import ArgumentParser, RawDescriptionHelpFormatter
from pathlib import Path

from zcm import __version__

# ---------------------------------------------------------------------------
# Help text
#
# Kept as module-level constants so the argparse setup below stays
# readable, and so translators / contributors can find all user-facing
# prose in one place.
# ---------------------------------------------------------------------------
ROOT_DESCRIPTION = """\
ZCombine — merge your project files into a single text file for AI.

Scans a project folder, collects the files you care about, skips the ones
you don't (node_modules, .git, build outputs, ...), and writes one clean
output ready to paste into an LLM. Configuration lives in zcm.config.json,
but every field can also be supplied as a command-line parameter. Command-
line flags always take priority over the config file.

Typical workflow:
  zcm init                     create a starter config
  zcm setup                    (or) open the graphical config editor
  zcm combine                  build zcm_output.txt
"""

ROOT_EPILOG = """\
examples:
  zcm init                     Create ./zcm.config.json with defaults.
  zcm setup                    Open the GUI to build the config visually.
  zcm combine                  Merge files using ./zcm.config.json.
  zcm combine -c /tmp/c.json   Use a config stored elsewhere.
  zcm combine -r ./src         Scan a different folder.
  zcm --version                Print version and exit.

config file:
  Written by `zcm init` and `zcm setup`; read by `zcm combine`.
  See the "_readme" array inside zcm.config.json for field docs.
  The config file is OPTIONAL — every field can be supplied on the
  command line instead. See `zcm combine --help`.

output:
  zcm_output.txt is written NEXT TO the config file (or in the cwd
  when no config file is present). The config file and the output
  file are always excluded from the merge.
"""

INIT_DESCRIPTION = """\
Create a starter zcm.config.json in the current working directory.

The generated file contains sensible defaults and an inline "_readme"
array documenting every field. Edit it by hand, or use `zcm setup` for a
graphical editor.
"""

INIT_EPILOG = """\
examples:
  zcm init                     Write ./zcm.config.json (fails if exists).
  zcm init --force             Overwrite an existing config.
"""

SETUP_DESCRIPTION = """\
Open the graphical configuration window.

The GUI lets you add/remove target patterns, ignore rules, and toggle
options such as strip_empty_lines and draw_mind_map. On save, it writes
zcm.config.json into the folder given as DIR (or the current directory).

If no DIR is given and the current directory is your home folder, the
GUI opens a folder picker first — useful when launched from a desktop
menu or file manager.
"""

SETUP_EPILOG = """\
examples:
  zcm setup                    Configure the current folder.
  zcm setup ~/code/myproject   Configure a specific folder.

note:
  On Windows the console window is hidden automatically when the GUI is
  launched from the file manager context menu.
"""

COMBINE_DESCRIPTION = """\
Merge project files according to zcm.config.json, or using explicit
command-line parameters when no config file is present.

Reads the config (if it exists), applies any command-line overrides on
top, walks `root` (pruning ignored directories in place so they are
never entered), and writes a single UTF-8 output file.

Because every config field has a matching command-line flag, the config
file is entirely optional: `zcm combine -t "*.py" -t "*.md"` is a
complete, self-contained invocation.

List flags (-t / -i) can be given either by repeating the flag or by
separating values with commas (or both):

    -t "*.py" -t "*.md"          repeated flag
    -t "*.py,*.md"               comma-separated
    -t "*.py" -t "*.md, *.js"    mixed

priority:
  CLI flags ALWAYS override the config file. For example, if the config
  has "draw_mind_map": true but you pass --no-mind-map, the mind-map is
  skipped. Use --show-config to print the resolved config and confirm
  which values came from where.
"""

COMBINE_EPILOG = """\
examples:
  zcm combine                       Use ./zcm.config.json (or defaults).
  zcm combine -c ./cfg/z.json       Use a config stored elsewhere.
  zcm combine -r ./src              Override the scan root.
  zcm combine -t "*.py"             Merge every Python file in the cwd.
  zcm combine -t "*.py,*.md"        Same, with a comma-separated list.
  zcm combine -t "*.py" -t "*.md" -i "tests/" -i "*.lock"
                                    Merge without any config file.
  zcm combine --no-mind-map         Skip the mind-map even if the config
                                    has "draw_mind_map": true.
  zcm combine --no-mind-map --show-config
                                    Print resolved config without merging.

list values (-t / -i):
  Both forms are accepted and can be freely mixed:
      -t "*.py" -t "*.md"           repeated flag
      -t "*.py,*.md"                comma-separated
      -t "*.py" -t "*.md, *.js"     mixed
  Whitespace around comma-separated items is stripped, and empty items
  are ignored, so trailing commas are harmless.

priority:
  1. CLI flags (highest)
  2. config file fields
  3. built-in defaults (lowest)
  CLI flags ALWAYS override the config file; missing flags fall back to
  the config file, then to the built-in defaults.

verifying overrides:
  `--show-config` prints the resolved config after applying all CLI
  overrides and exits without combining. Each field is tagged [CLI] or
  [config] so you can see at a glance which source won.

resolution order for the scan root:
  1. --root flag (highest priority)
  2. the "root" field inside the config file
  3. the folder that contains the config file (or the cwd)

output policy:
  The output file is written next to the config file when one exists,
  otherwise in the current working directory.
"""

# ---------------------------------------------------------------------------
# List-argument expansion
# ---------------------------------------------------------------------------
def _expand_list_arg(values: list[str] | None) -> list[str] | None:
    """Flatten comma-separated list-flag values into a single list.

    Both the repeated-flag form and the comma-separated form are
    supported, and they can be freely mixed:

        -t "*.py" -t "*.md"         -> ["*.py", "*.md"]
        -t "*.py,*.md"              -> ["*.py", "*.md"]
        -t "*.py" -t "*.md, *.js"   -> ["*.py", "*.md", "*.js"]

    Each item is stripped of surrounding whitespace and empty items are
    dropped, so ``-t "*.py,"`` behaves the same as ``-t "*.py"``.

    Returns ``None`` when the flag was not supplied at all, preserving
    the "not overridden" signal for the caller.
    """
    if values is None:
        return None
    expanded: list[str] = []
    for raw in values:
        for item in raw.split(","):
            item = item.strip()
            if item:
                expanded.append(item)
    return expanded

# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------
def build_parser() -> ArgumentParser:
    """Build and return the top-level argparse parser."""
    parser = ArgumentParser(
        prog="zcm",
        description=ROOT_DESCRIPTION,
        epilog=ROOT_EPILOG,
        formatter_class=RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--version", "-v",
        action="version",
        version=f"ZCombine v{__version__}",
    )

    # Subcommands; each gets its own help text block.
    sub = parser.add_subparsers(
        dest="command",
        metavar="<command>",
        title="commands",
        description="Run `zcm <command> --help` for details on a command.",
    )

    # ----- init ---------------------------------------------------------
    init_p = sub.add_parser(
        "init",
        help="Create a default zcm.config.json in the current folder.",
        description=INIT_DESCRIPTION,
        epilog=INIT_EPILOG,
        formatter_class=RawDescriptionHelpFormatter,
    )
    init_p.add_argument(
        "--force", "-f",
        action="store_true",
        help="overwrite an existing zcm.config.json",
    )

    # ----- setup --------------------------------------------------------
    setup_p = sub.add_parser(
        "setup",
        help="Open the graphical configuration window.",
        description=SETUP_DESCRIPTION,
        epilog=SETUP_EPILOG,
        formatter_class=RawDescriptionHelpFormatter,
    )
    setup_p.add_argument(
        "directory", nargs="?", default=None, metavar="DIR",
        help="folder to configure (default: current working directory)",
    )

    # ----- combine ------------------------------------------------------
    #
    # Every field of ZcmConfig can be overridden from the command line.
    # The defaults on the override flags are None so that "not passed"
    # is distinguishable from "passed with a falsy value". When an
    # override is None, the config file (or built-in default) wins.
    #
    # Priority: CLI flag > config file > built-in default.
    combine_p = sub.add_parser(
        "combine",
        help="Merge project files using a zcm.config.json file.",
        description=COMBINE_DESCRIPTION,
        epilog=COMBINE_EPILOG,
        formatter_class=RawDescriptionHelpFormatter,
    )

    # --- File / path selection -----------------------------------------
    combine_p.add_argument(
        "--config", "-c",
        type=Path, default=None,
        metavar="PATH",
        help="path to zcm.config.json (default: ./zcm.config.json)",
    )
    combine_p.add_argument(
        "--root", "-r",
        type=Path, default=None,
        metavar="PATH",
        help="override the scan root from the config file",
    )

    # --- Pattern lists (repeatable, comma-separated accepted) ----------
    combine_p.add_argument(
        "--target", "-t",
        action="append", default=None,
        metavar="PATTERN[,PATTERN...]",
        help="include pattern(s), e.g. '*.py' or '*.py,*.md' (repeatable)",
    )
    combine_p.add_argument(
        "--ignore", "-i",
        action="append", default=None,
        metavar="PATTERN[,PATTERN...]",
        help="exclude pattern(s), e.g. 'node_modules/' or 'dist/,*.lock' (repeatable)",
    )

    # --- Output file ---------------------------------------------------
    combine_p.add_argument(
        "--output-file", "-o",
        default=None,
        metavar="NAME",
        help="name of the merged output file (default: zcm_output.txt)",
    )

    # --- Boolean toggles -----------------------------------------------
    #
    # Note: argparse.BooleanOptionalAction is Python 3.9+. This project
    # still supports Python 3.8, so we use paired --flag / --no-flag
    # arguments inside a mutually-exclusive group instead. Each pair
    # shares a single ``dest`` and defaults to None ("not specified");
    # argparse keeps the first-added action's default, so the pair
    # consistently reports None when neither flag is passed.
    strip_group = combine_p.add_mutually_exclusive_group()
    strip_group.add_argument(
        "--strip-empty-lines", dest="strip_empty_lines",
        action="store_true", default=None,
        help="remove blank lines from the merged output",
    )
    strip_group.add_argument(
        "--keep-empty-lines", dest="strip_empty_lines",
        action="store_false",
        help="preserve blank lines in the merged output",
    )

    mindmap_group = combine_p.add_mutually_exclusive_group()
    mindmap_group.add_argument(
        "--draw-mind-map", dest="draw_mind_map",
        action="store_true", default=None,
        help="prepend a project tree to the merged output",
    )
    mindmap_group.add_argument(
        "--no-mind-map", dest="draw_mind_map",
        action="store_false",
        help="skip the project tree",
    )

    gitignore_group = combine_p.add_mutually_exclusive_group()
    gitignore_group.add_argument(
        "--git-ignore", dest="git_ignore",
        action="store_true", default=None,
        help="append output_file to .gitignore",
    )
    gitignore_group.add_argument(
        "--no-git-ignore", dest="git_ignore",
        action="store_false",
        help="leave .gitignore untouched",
    )

    # --- Diagnostics ---------------------------------------------------
    combine_p.add_argument(
        "--show-config",
        action="store_true",
        help="print the resolved config (after overrides) and exit",
    )

    return parser

# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    """Parse arguments and dispatch to the right handler.

    ``argv`` is injected so tests can call ``main([...])`` without
    touching ``sys.argv``.
    """
    argv = sys.argv[1:] if argv is None else argv
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "init":
        from zcm.init_cmd import run_init
        return run_init(force=args.force)

    if args.command == "setup":
        # Resolve optional target directory before touching the GUI.
        target_dir: Path | None = None
        if args.directory:
            target_dir = Path(args.directory).expanduser()
            if not target_dir.is_dir():
                print(f"[!] Not a directory: {target_dir}", file=sys.stderr)
                return 1
        from zcm._console import hide_console_if_own
        hide_console_if_own()
        from zcm.gui.app import run_gui
        return run_gui(target_dir=target_dir)

    if args.command == "combine":
        from zcm.combiner import run_combine
        return run_combine(
            config_path=args.config,
            root_override=args.root,
            target_override=_expand_list_arg(args.target),
            ignore_override=_expand_list_arg(args.ignore),
            output_file_override=args.output_file,
            strip_empty_lines_override=args.strip_empty_lines,
            draw_mind_map_override=args.draw_mind_map,
            git_ignore_override=args.git_ignore,
            show_config=args.show_config,
        )

    # No subcommand → print help.
    parser.print_help()
    return 0