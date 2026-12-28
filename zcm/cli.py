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

ROOT_DESCRIPTION = """\
ZCombine — merge your project files into AI-ready text outputs.

Scans a project folder, collects the files you care about, skips the ones
you don't (node_modules, .git, build outputs, ...), and writes clean output
files inside a dedicated output folder ready to paste into an LLM.
Configuration lives in zcm.config.json, but every field can also be supplied
as a command-line parameter. Command-line flags always take priority over
the config file.

Typical workflow:
  zcm init                     create a starter config
  zcm setup                    (or) open the graphical config editor
  zcm combine                  build the zcm_output/ folder
"""

ROOT_EPILOG = """\
examples:
  zcm init                     Create ./zcm.config.json with defaults.
  zcm setup                    Open the GUI to build the config visually.
  zcm combine                  Merge files using ./zcm.config.json.
  zcm combine -c /tmp/c.json   Use a config stored elsewhere.
  zcm combine -r ./src         Scan a different folder.
  zcm combine --files-per-part 10
                               Split into parts of 10 files each.
  zcm combine --no-split-output
                               Write a single combined.txt inside zcm_output/.
  zcm --version                Print version and exit.

config file:
  Written by `zcm init` and `zcm setup`; read by `zcm combine`.
  See the "_readme" array inside zcm.config.json for field docs.
  The config file is OPTIONAL — every field can be supplied on the
  command line instead. See `zcm combine --help`.

output:
  The output folder (default: zcm_output/) is written NEXT TO the config
  file (or in the cwd when no config file is present). The config file
  and the output folder are always excluded from the merge.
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
options such as split_output, files_per_part, strip_empty_lines, and
draw_mind_map. On save, it writes zcm.config.json into the folder given
as DIR (or the current directory).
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
never entered), and writes UTF-8 output files into the output folder.
When splitting is enabled (default), files are batched into sequential
part_01.txt, part_02.txt, ... files alongside a parts.txt manifest.
"""

COMBINE_EPILOG = """\
examples:
  zcm combine                       Use ./zcm.config.json (or defaults).
  zcm combine -c ./cfg/z.json       Use a config stored elsewhere.
  zcm combine -r ./src              Override the scan root.
  zcm combine -o my_dump            Write output into ./my_dump/.
  zcm combine --files-per-part 15   Batch 15 files per part.
  zcm combine --no-split-output     Write a single combined.txt inside output_dir/.
  zcm combine --no-mind-map --show-config
                                    Print resolved config without merging.
"""


def _expand_list_arg(values: list[str] | None) -> list[str] | None:
    """Flatten comma-separated list-flag values into a single list."""
    if values is None:
        return None
    expanded: list[str] = []
    for raw in values:
        for item in raw.split(","):
            item = item.strip()
            if item:
                expanded.append(item)
    return expanded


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
    combine_p = sub.add_parser(
        "combine",
        help="Merge project files using a zcm.config.json file.",
        description=COMBINE_DESCRIPTION,
        epilog=COMBINE_EPILOG,
        formatter_class=RawDescriptionHelpFormatter,
    )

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
    combine_p.add_argument(
        "--output-dir", "-o",
        default=None,
        metavar="NAME",
        help="name of the output folder (default: zcm_output)",
    )
    combine_p.add_argument(
        "--files-per-part", "-n",
        type=int, default=None,
        metavar="N",
        help="maximum number of source files per part when splitting (default: 25)",
    )

    # Paired boolean flags (Python 3.8 compatible; no BooleanOptionalAction).
    split_group = combine_p.add_mutually_exclusive_group()
    split_group.add_argument(
        "--split-output", dest="split_output",
        action="store_true", default=None,
        help="split output into sequential part files + parts.txt",
    )
    split_group.add_argument(
        "--no-split-output", dest="split_output",
        action="store_false",
        help="write a single combined.txt inside the output folder",
    )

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
        help="prepend a project tree to the first output file",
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
        help="append output_dir/ to .gitignore",
    )
    gitignore_group.add_argument(
        "--no-git-ignore", dest="git_ignore",
        action="store_false",
        help="leave .gitignore untouched",
    )

    combine_p.add_argument(
        "--show-config",
        action="store_true",
        help="print the resolved config (after overrides) and exit",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Parse arguments and dispatch to the right handler."""
    argv = sys.argv[1:] if argv is None else argv
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "init":
        from zcm.init_cmd import run_init
        return run_init(force=args.force)

    if args.command == "setup":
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
            output_dir_override=args.output_dir,
            split_output_override=args.split_output,
            files_per_part_override=args.files_per_part,
            strip_empty_lines_override=args.strip_empty_lines,
            draw_mind_map_override=args.draw_mind_map,
            git_ignore_override=args.git_ignore,
            show_config=args.show_config,
        )

    parser.print_help()
    return 0
