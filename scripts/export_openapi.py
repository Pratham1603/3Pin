"""Export the canonical FastAPI OpenAPI schema without starting the app."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def export_openapi() -> dict:
    from backend.app.config import Settings
    from backend.app.main import create_app

    settings = Settings(
        _env_file=None,
        app_name="3PIN",
        allowed_workspace_roots=[],
    )
    app = create_app(settings)
    return app.openapi()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Write schema JSON to this path instead of stdout.",
    )
    args = parser.parse_args(argv)
    text = json.dumps(export_openapi(), indent=2, sort_keys=True) + "\n"
    if args.output is None:
        sys.stdout.write(text)
    else:
        output = args.output.resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text, encoding="utf-8")
        print(f"Wrote OpenAPI schema to {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
