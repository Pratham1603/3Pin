from scripts.anonymize_fixtures import redact_jsonl_records, redact_local_paths


def test_redact_local_paths_uses_stable_fixture_placeholders() -> None:
    value = {
        "workspace": r"C:\Users\ExampleUser\agenthub-sandbox",
        "edit": r"C:\Users\ExampleUser\agenthub-sandbox\src\app.py",
        "project": r"C:\Users\ExampleUser\3pin\backend",
        "managed": r"C:\Users\ExampleUser\3pin-worktrees\repo\thread",
        "other": r"C:\Users\SomeoneElse\Downloads\capture.jsonl",
    }

    redacted = redact_local_paths(value)

    assert redacted == {
        "workspace": "<WORKSPACE>",
        "edit": r"<WORKSPACE>\src\app.py",
        "project": r"<PROJECT>\backend",
        "managed": r"<WORKTREE_ROOT>\repo\thread",
        "other": r"<USER_HOME>\Downloads\capture.jsonl",
    }


def test_redact_jsonl_records_handles_path_split_across_acp_chunks() -> None:
    records = [
        {
            "message": {
                "params": {
                    "update": {
                        "messageId": "m1",
                        "content": {"type": "text", "text": "Root: C:\\Users\\"},
                    }
                }
            }
        },
        {
            "message": {
                "params": {
                    "update": {
                        "messageId": "m1",
                        "content": {"type": "text", "text": "ExampleUser\\agenthub-s"},
                    }
                }
            }
        },
        {
            "message": {
                "params": {
                    "update": {
                        "messageId": "m1",
                        "content": {"type": "text", "text": "andbox\\README.md"},
                    }
                }
            }
        },
    ]

    redacted = redact_jsonl_records(records)
    chunks = [
        record["message"]["params"]["update"]["content"]["text"]
        for record in redacted
    ]

    assert "ExampleUser" not in "".join(chunks)
    assert "<WORKSPACE>\\README.md" in "".join(chunks)
