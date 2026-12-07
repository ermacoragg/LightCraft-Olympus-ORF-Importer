"""Entrypoint used by Finder setup, the mount monitor and compatibility shims."""
import os
from pathlib import Path
import sys


def main():
    os.environ.setdefault("LIGHTCRAFT_RUNTIME_DIR", str(Path(sys.argv[0]).resolve().parent))
    if sys.argv[1:] == ["--version"]:
        from importer import VERSION

        print(VERSION)
        return 0
    if sys.argv[1:2] == ["--inbox"]:
        del sys.argv[1]
        from importer import main as import_inbox

        return import_inbox()
    from sd_import import cli

    return cli()


def entry():
    sys.exit(main())
