"""One-time Google sign-in for your YouTube channel. Secrets never printed."""

from __future__ import annotations

import argparse
import sys

from . import core


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="youtube-safe-auth",
        description="Sign in to Google (pick your YouTube channel). "
                    "Client JSON path comes from YOUTUBE_SAFE_CLIENT_SECRET "
                    "or ~/.youtube-safe-mcp/client_secret.json.")
    parser.parse_args(argv)
    try:
        title = core.sign_in()
    except core.AuthError as error:
        print(f"Sign-in failed: {error}", file=sys.stderr)
        return 1
    print(f"Signed in to '{title}'. Token saved locally (0600).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
