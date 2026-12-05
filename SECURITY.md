# Security policy
- **Supported versions:** only the latest 0.x release.
- **Report vulnerabilities privately** via GitHub "Report a vulnerability" (Security tab). Do not open public issues for security problems. Expect an acknowledgement within 7 days.
- Please allow a reasonable period (90 days) to fix before public disclosure.
- Known limits today: the dashboard listens on localhost only and has no authentication; the lock screen is a deterrent, not a security boundary; workers run as your own user (no sandbox). Do not expose the dashboard to a network.
- Never commit passwords, keys, tokens, student data or institutional configuration. CI runs secret scanning.
