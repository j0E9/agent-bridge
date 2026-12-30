---
name: fix-bugs
description: Something is broken, crashes, is slow or shows an error, and the cause isn't certain yet.
---
Find the real cause first, then fix it once.

1. **See it fail.** Repeat the problem with the shortest steps you can find, and keep the exact error. If you can't repeat it, collect facts (logs, version, device, time) and say that you couldn't; don't guess a fix.
2. **Narrow it down.** Read the whole error from its first line. Check what changed last (`git log`, `git diff`). Halve the search: does it still fail with half of the input, an older version, or without the part you suspect?
3. **Name the cause in one sentence** that explains everything you saw. If something doesn't fit, you haven't found it yet. Test the idea with one small experiment before you change code.
4. **Write a test that fails** because of this bug, if the project has tests.
5. **Fix the cause, not the sign.** No hidden errors, longer waits or special cases to make it go quiet. Keep the change small and leave unrelated code alone.
6. **Look for the same mistake** in similar places.
7. **Prove it.** The test passes, the first steps now work, and the other tests still pass.

After two fixes that didn't work, stop changing code: write down what you know for sure, and start again at step 2, or let a teammate look with fresh eyes.

Report: what was wrong, why it happened, what you changed, and how you know that it works.
