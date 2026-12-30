---
name: review-code
description: Checking a teammate's or your own changes before they are called finished or merged.
---
Look for what would really hurt. Read the change (`git diff` against the main branch), then the code around it.

Check in this order:
1. **Does it do what the user asked?** All of it, and nothing they didn't ask for.
2. **Is it right?** Edge cases, wrong or missing input, errors that are swallowed, things that happen at the same time, half-finished work after a crash, time zones, rounding of money.
3. **Is it safe?** Permissions checked on the server, no keys in the code, input never put straight into a database query, command or page, no lost or overwritten data.
4. **Does it fit?** It uses what the project already has, and follows its style. Nothing is there twice, nothing is unused.
5. **Is it tested?** Would the new tests fail without the change? Try it if you aren't sure.

For each problem give: file and line, what goes wrong with which input, how bad it is, and the fix. Check it in the code before you report it. Leave out matters of taste.

Fix small things yourself if nobody else is working on that file. Else send the author one list with the worst first. If it is good, say so in one sentence.
