"""Build and launch Ultron's native, silent macOS hologram overlay."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

SOURCE = Path(__file__).with_name("macos_overlay_ui.swift")
HTML = Path(__file__).with_name("macos_overlay_hud.html")
BINARY = Path.home() / ".openjarvis" / "bin" / "ultron-overlay"
SWIFTC = Path("/usr/bin/swiftc")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-port", type=int, default=8010)
    parser.add_argument("--frontend-port", type=int, default=5180)
    args = parser.parse_args(argv)
    if sys.platform != "darwin":
        parser.error("the native Ultron overlay requires macOS")
    if not SOURCE.is_file() or not HTML.is_file():
        parser.error("the native Swift and HUD HTML sources must be beside this module")

    newest_source = max(SOURCE.stat().st_mtime_ns, HTML.stat().st_mtime_ns)
    if not BINARY.is_file() or BINARY.stat().st_mtime_ns < newest_source:
        BINARY.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                str(SWIFTC),
                "-module-cache-path",
                str(BINARY.parent / "swift-module-cache"),
                "-parse-as-library",
                "-O",
                "-framework",
                "AppKit",
                "-framework",
                "WebKit",
                "-framework",
                "Foundation",
                "-framework",
                "AVFoundation",
                str(SOURCE),
                "-o",
                str(BINARY),
            ],
            check=True,
        )
        BINARY.chmod(0o755)

    os.execv(
        str(BINARY),
        [
            str(BINARY),
            "--api-port",
            str(args.api_port),
            "--frontend-port",
            str(args.frontend_port),
            "--html-path",
            str(HTML),
        ],
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
