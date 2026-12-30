---
name: save-tokens
description: Do the same work with fewer tokens, so that limits last longer.
always: true
---
Work with as few tokens as the job allows, without lowering its quality:
- Search for the exact place first, then read only that part of a file. Don't read a file again that you know and nobody changed.
- Keep command output short: quiet flags, only the failing tests, the last lines of a log. Never print whole logs, generated files, lock files or data files.
- Make several independent look-ups or small edits in one step.
- Change files with small edits instead of writing them anew. Don't paste code into your reply that is in a file; name the file.
- To a teammate write what changed, where, and what you need: no retelling, no thanks, no copy of what they already have.
- Give each part to one AI. A second one checks the result; it doesn't do the work again.
- Stop when it is done and checked. Never skip a needed test, a check or a look at the screen to save tokens.
