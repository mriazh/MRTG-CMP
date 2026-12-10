# Task 2 Report: Shared focus-visible styling

## Summary
Added a shared `:focus-visible` outline (2px solid var(--primary), 2px offset) in `base.html`. Removed local `outline: none` suppressions from console, dashboard, logs, login, and orbit templates so shared visible focus applies while existing pointer `:focus` border/box-shadow styling remains.

## Tests
- Focused test `test_shared_focus_visible_outline_replaces_audited_suppressions`: PASS
- `pytest -q tests/test_web.py`: 2 pre-existing unrelated failures (historical date partition, router marker); all focus-related assertions pass
- `git diff --check`: clean

## Files changed
- src/mrtg_cmp/web/templates/base.html
- src/mrtg_cmp/web/templates/console.html
- src/mrtg_cmp/web/templates/dashboard.html
- src/mrtg_cmp/web/templates/login.html
- src/mrtg_cmp/web/templates/logs.html
- src/mrtg_cmp/web/templates/orbit.html
- tests/test_web.py

## Commit
pending

## Notes
- No dialogs/focus management changes (Task 3).
- No palette redesign or dependency changes.
