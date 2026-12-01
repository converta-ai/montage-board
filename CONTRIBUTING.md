# Contributing

Thanks for looking! The fastest way to a merged PR:

1. **Open an issue first** for anything bigger than a typo.
2. **House rules:**
   - **no dead UI:** every button, link or clickable element does something real; a feature
     that is not configured is hidden, not shown as a placeholder;
   - the board never sends anything outside `MONTAGE_ROOT` and never fetches private/loopback
     URLs on an agent's request — keep it that way;
   - keys and secrets live in `.env` (agent keys) or credential files (LiteLLM key), never in
     code, tests or docs;
   - every API change is reflected in `docs/API.md` — `tests/test_docs.py` fails otherwise.
3. **Check before you push:** `python -m pytest` must be green.
4. **Schema changes** go through the numbered migrations in `app/db.py`; add a test like
   `tests/test_migration4.py` for anything that moves existing data.

The UI is in Russian today; English and Ukrainian strings are a welcome contribution.

By contributing you agree that your contribution is licensed under the MIT License.
