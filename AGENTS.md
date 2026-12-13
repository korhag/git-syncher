# Git Syncher repository instructions

## Versioning and changelog

Follow the [existing release policy](.cursor/rules/changelog.mdc) automatically.
Whenever a task changes app behavior, the UI, APIs, scripts, security, or
user-facing documentation, update the changelog and app version in the same
task without waiting for a reminder. Group related changes into one release.

Skip a release when the only changes are internal instructions, comments,
formatting, tests, or refactoring that preserves behavior.

1. Choose the next version using Semantic Versioning. Use a patch for fixes
   or documentation-only updates, a minor version for new features, and a
   major version for breaking changes. Use the highest applicable increment.
2. Add a new `## [X.Y.Z] - YYYY-MM-DD` heading with today's date above the
   latest release in `CHANGELOG.md`. Preserve all previous entries. Never
   create an `Unreleased` section.
3. Follow Keep a Changelog. Use only relevant groups in this order —
   `Added`, `Changed`, `Deprecated`, `Removed`, `Fixed`, `Security`. Write short
   bullets explaining what changed and why it matters to users.
4. Set `__version__` in `app/__init__.py` to the same `X.Y.Z`.

Before finishing, verify that the newest dated entry covers the changes,
its version matches the app, and all previous releases remain intact.
