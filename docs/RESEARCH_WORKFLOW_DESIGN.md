# Design: finding ideas in steps, and a better Build mode (v1.16.0)

## Finding ideas is a mode of its own

The mode list gets **Find ideas or opportunities**. The existing Research mode stays for questions and for developing one
idea, because ten turns would be far too much for "explain point 2". Build, Research and Discuss keep using the relay.

`research.py` runs the steps. It decides who does what and when; `Lane` still runs the agents, so stopping, progress,
sign-in help, accounts and attached files work as before.

| Step | Who | Gets | Makes |
|---|---|---|---|
| 1. Discover | everyone, apart | the user's full request, a starting angle | `discovery.md` |
| 2. Collect evidence | everyone, apart | its own list | `evidence.md` |
| 3. Question each other | everyone, apart | the others' `evidence.md` | `review.md` |
| 4. Improve | the lead | all evidence and reviews | `shortlist.md`, ideas numbered O1, O2... |
| 5. Challenge | everyone, apart | the shortlist | `challenge.md`, one verdict for each idea |
| 6. Final report | the lead | everything, and a table of the verdicts | `final-report.md` |

Starting angles: Claude looks from the market and customer side, Codex from the technical side, others from daily use or
from cost and operations. They may go beyond it.

## What the app enforces, not the instructions

- **Independence.** Each agent works in a private folder of its own with a random name, outside the project, and in a
  fresh session. It isn't told where the others work. Notes and relaying are off, and the team's messages aren't added to its prompt.
- **The barrier.** A step ends when every agent has delivered its file. Only then are the files copied to the project
  (`research/<date and name>/`) and to the folders of those who need them.
- **Delivery.** No file: a long reply is saved as the file, else the agent is asked once more, else the run pauses.
- **Rejections need a source.** A `REJECTED` verdict without a link counts as `UNVERIFIED`. An idea is only rejected
  if everyone rejects it; otherwise it is shown as disputed.
- **Disagreement stays visible.** The app itself adds the table of verdicts to the final report.
- **No hop limit.** The number of turns is fixed: 4 for each agent and 2 for the lead, plus at most one repeat for each.

Finding nothing is allowed. The report then still names the strongest unverified ideas and the cheapest test for each.

## State

In the project's file under `research`: the request, team, lead, step, who has finished it, sessions, folders, and
`running`, `stopped` or `done`. A stop, an error or closing the app leaves it `stopped`; **Continue** starts only those who hadn't
finished. What the user writes meanwhile goes to those at work and into every later step, for everyone alike.

The agents' normal project sessions aren't touched. They get the final answer with their next message.

## Build mode, and the relay in general

| Problem | Change |
|---|---|
| The request was cut or retold | The user's messages reach teammates in full (up to 24,000 characters) |
| Old restrictions | Rule: the latest message counts; a restriction holds for the task it was given with, unless the user made it general |
| One works, the other waits | After 90 seconds without a note, the app reminds the first agent once to hand over a part |
| Small part | Rule: check every point of the request before `[DONE]`, and list what is missing |
| Lost connection | The app tries again after 15, 60 and 180 seconds, in the same session |
| Waiting messages | An agent with nothing to do ends with `[WAITING]`. While a teammate works, that isn't passed on and costs no hop, unless it holds real news |
| Same files | Rule: a git worktree of its own when both change code at the same time |
| Tests only | Rule: also start the real program and use it, and say what couldn't be tried |
| Looking things up | Web search also in Build and Discuss mode |

Commands are still reviewed as before.
