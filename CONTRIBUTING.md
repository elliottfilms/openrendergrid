# Contributing
1. Fork, branch from `dev` (`feature/<name>`), open a pull request to `dev`; `main` holds stable releases only.
2. Keep to the standard library unless discussed. Match the existing style; keep functions small.
3. Tests: `python3 -W ignore -m unittest discover -s tests` must pass. Anything touching files must not delete or overwrite user data; add a test for that.
4. Never commit hostnames, usernames, licence servers, keys or student data.
5. Releases: bump `VERSION`, update `CHANGELOG.md`, tag `vX.Y.Z` on `main`; the release workflow builds the archive, manifest and SHA-256 checksums only if tests pass.
6. Issues: say OS, Houdini version, what you ran, and the (redacted) log.
By contributing you agree your work is licensed under Apache-2.0. Be kind; see CODE_OF_CONDUCT.md.
