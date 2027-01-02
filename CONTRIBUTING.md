# Contributing to Heliopause

Thank you for helping improve Heliopause.

## Running the tests

Heliopause uses stdlib Python (3.9+) and vanilla JavaScript with no runtime dependencies. Install the test dependency in editable mode and run pytest:

```bash
python3 -m pip install -e ".[dev]"
python3 -m pytest tests -q
```

All tests must run against temporary folders (`tmp_path`) and never touch a real home folder, `~/.heliopause`, `~/heliopause-lab`, `~/.atlas`, `~/atlas-lab`, or port `4300`.

`pytest` is the only configured dev dependency; no external linter or type-checker is configured. Optionally run `python3 -m compileall -q atlas tests` and `shellcheck -S warning install.sh scripts/*.sh` locally.

## Pull requests

- Keep pull requests small, focused, and accompanied by tests covering the change and its refusal/error paths.
- Keep all filesystem writes under `atlas/` routed through `atlas/labfs.py` so `tests/test_fs_guard.py` stays green.
- Do not add new runtime dependencies.

## Privacy and secrets

- Never commit API keys, tokens, credentials, personal home paths, or private chat transcripts in code, tests, or fixtures.
- Before opening a PR, make sure `tests/test_scrub.py` and `tests/test_shipped_wording.py` pass.

## Licence

Heliopause is licensed under the Apache License, Version 2.0 ([LICENSE](LICENSE)). No CLA or DCO sign-off is required: by submitting a pull request, you agree that your contribution is licensed under Apache-2.0.
