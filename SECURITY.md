# Security policy

JevDive controls a real mouse and keyboard, so security reports matter a lot.

## Reporting a vulnerability

Please **do not open a public issue**. Use
[GitHub private vulnerability reporting](https://github.com/DrGekoz/JevDive/security/advisories/new)
instead. Include what you found, how to reproduce it, and the impact you expect.

You'll get a reply within 7 days. Once a fix ships we'll credit you, unless you
prefer otherwise.

## In scope

- Ways for on-screen content (web pages, documents, messages) to make JevDive
  act without the user's intent (prompt injection that bypasses review)
- Bypasses of the review step for sensitive actions
- Opening URL schemes or files that should be refused
- Leaks of API keys or screenshots

## Supported versions

Only the latest release on `main` gets security fixes.
