"""Replace developer-local paths in captured JSONL fixtures with placeholders."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

FIXTURE_ROOT = Path(__file__).resolve().parents[1] / "backend" / "tests" / "fixtures"
_USER_PREFIX = r"[A-Z]:[\\/]+Users[\\/]+[^\\/:*?\"<>|\r\n]+[\\/]+"
_PATH_REPLACEMENTS = (
    (re.compile(rf"(?i){_USER_PREFIX}agenthub-sandbox(?=\\|$)"), "<WORKSPACE>"),
    (re.compile(rf"(?i){_USER_PREFIX}3pin-worktrees(?=\\|$)"), "<WORKTREE_ROOT>"),
    (re.compile(rf"(?i){_USER_PREFIX}3pin(?=\\|$)"), "<PROJECT>"),
)
_USER_HOME = re.compile(r"(?i)[A-Z]:[\\/]+Users[\\/]+[^\\/:*?\"<>|\r\n]+")


def redact_local_paths(value: Any) -> Any:
    """Recursively replace Windows user paths in JSON values with stable labels."""
    if isinstance(value, str):
        redacted = value
        for pattern, replacement in _PATH_REPLACEMENTS:
            redacted = pattern.sub(replacement, redacted)
        return _USER_HOME.sub("<USER_HOME>", redacted)
    if isinstance(value, list):
        return [redact_local_paths(item) for item in value]
    if isinstance(value, dict):
        return {key: redact_local_paths(item) for key, item in value.items()}
    return value


def redact_jsonl_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Redact paths, including paths split across adjacent ACP text chunks."""
    redacted = [redact_local_paths(record) for record in records]
    index = 0
    while index < len(redacted):
        update = _text_update(redacted[index])
        if update is None:
            index += 1
            continue
        message_id, content = update
        group = [(index, content)]
        cursor = index + 1
        while cursor < len(redacted):
            next_update = _text_update(redacted[cursor])
            if next_update is None or next_update[0] != message_id:
                break
            group.append((cursor, next_update[1]))
            cursor += 1
        joined = "".join(item["text"] for _, item in group)
        cleaned = redact_local_paths(joined)
        if cleaned != joined:
            group[0][1]["text"] = cleaned
            for _, item in group[1:]:
                item["text"] = ""
        index = cursor
    return redacted


def _text_update(record: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """Return the ACP message ID and text content object for an update chunk."""
    message = record.get("message")
    params = message.get("params") if isinstance(message, dict) else None
    update = params.get("update") if isinstance(params, dict) else None
    content = update.get("content") if isinstance(update, dict) else None
    message_id = update.get("messageId") if isinstance(update, dict) else None
    if (
        isinstance(message_id, str)
        and isinstance(content, dict)
        and content.get("type") == "text"
        and isinstance(content.get("text"), str)
    ):
        return message_id, content
    return None


def anonymize_jsonl(path: Path) -> bool:
    """Anonymize a JSONL fixture, returning whether any content changed."""
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    records = [json.loads(line) for line in lines if line.strip()]
    redacted = redact_jsonl_records(records)
    if redacted == records:
        return False
    path.write_text(
        "".join(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n" for record in redacted),
        encoding="utf-8",
        newline="\n",
    )
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--write",
        action="store_true",
        help="write anonymized JSONL fixtures (default is check-only)",
    )
    args = parser.parse_args()
    changed: list[Path] = []
    for path in sorted(FIXTURE_ROOT.rglob("*.jsonl")):
        # Check-only mode must not write. Compare a redacted in-memory result first.
        lines = path.read_text(encoding="utf-8-sig").splitlines()
        records = [json.loads(line) for line in lines if line.strip()]
        if redact_jsonl_records(records) == records:
            continue
        changed.append(path)
        if args.write:
            anonymize_jsonl(path)

    for path in changed:
        print(path.relative_to(FIXTURE_ROOT))
    if changed and not args.write:
        print("Run with --write to update these fixtures.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
