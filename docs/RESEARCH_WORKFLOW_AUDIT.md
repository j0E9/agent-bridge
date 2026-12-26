# Audit: how the team researched and built before v1.16.0

Based on the code of v1.15.0 and on about 370 messages from four real projects (three building, one looking for ideas).
Project names and contents are left out on purpose.

## What happened to a Research message

| Step | What the code did (`bridge.py`) |
|---|---|
| 1. Sent | `POST /api/projects/<id>/send` stored the message and called `ProjectWorker.submit()`. |
| 2. Who gets it | To the team: only the **first** agent got it, with the `DECIDE` rule, and told the others what to do. To everyone: all started at once with the `TOGETHER` rule, which tells them to split the work. |
| 3. Rules | `Lane.handle()` put the mode's rules in front of the message. |
| 4. Run | `run_agent()` started the command-line tool in the **project folder**, or called the model. |
| 5. Memory | Each agent continued its own project session. `Lane.missed()` added what the team had said since its last turn. |
| 6. Passing on | Each reply went to the next agent. Notes (`[TO NAME]`) went at once, also into work already going on. |
| 7. Files | All agents worked in the same folder and could read and change each other's files at any time. |
| 8. Finished | One agent wrote `[DONE]`; another got `CONFIRM_RESEARCH` and could end it. |
| 9. Limit | Every reply and note used one hop. At zero the relay paused. |
| 10. Answer | `ProjectWorker.end()` marked the last answer as final. |

## Confirmed problems in research

| Problem | Evidence |
|---|---|
| **The second agent didn't get the user's request.** `missed()` cut every message to 3,000 characters, and also the user's. The first agent then retold the request in its own words. | All five long requests (6,700 to 11,300 characters) were cut. In three rounds the second agent asked for the missing part. |
| **No independent discovery.** | The first agent planned the search and split the fields, so each field was searched by one agent only. "Independent" was a promise in the text; nothing enforced it. |
| **Conclusions leaked early.** | In one round an agent wrote "none passes yet" one minute in, before either had researched. In the end none passed. |
| **Only two outcomes: survives or rejected.** | 19 candidates were checked in two rounds, 0 survived. Several were rejected because evidence for a gap wasn't *found*. |
| **The search was short and stopped at rejection.** | The last round took 9 minutes for 10 problems. Nobody had the task to improve a weak candidate. |
| **Finished too early.** | Four times an agent wrote `[DONE]`, and the other then said it was still changing the same file. |
| **The hop limit cut work off.** | Twice, in the middle of checking. |
| **Waiting messages.** | 13 of 128 replies mostly said "I'm waiting for the other". Each cost a turn and a hop. |

**Not a fault of the app:** the requests in the rounds that ended with "none" also asked for that. They had strict
rejection rules (reject what was already demonstrated or combines existing parts) and said not to force a winner. A better
process gives the user the best leads and what each one lacks, but it won't and shouldn't ignore such rules.

## Confirmed problems in building

| Problem | Evidence |
|---|---|
| **A teammate didn't know the user's words.** Same cause as above, and a message to one agent was often only retold. | Three times an agent said the task never reached it; it once pushed work against a "don't push" it hadn't seen. |
| **Old restrictions never ended.** | A "don't push" from the first task was repeated in 15 messages over two days, in tasks where the user hadn't said it. |
| **One worked, the other waited.** | The first sign to the teammate came after 4 to 5 minutes in four tasks, and once after 36 minutes. |
| **Stopped at a small part.** | A request for many features ended with two, and the user had to ask again. |
| **A lost connection ended the work.** | Seven failures in one project; the work stood still until the user wrote "continue". Claude's own error texts were passed on as replies (fixed in v1.15.0). |
| **Waiting messages.** | Eight replies, as in research. |
| **Same folder, same files.** | One agent's commit took in the other's unfinished change, and one moved files aside by mistake. |
| **Tests only.** | Results were reported as finished though the program itself had never been started. |

## Possible improvements, not done

- Running each agent under its own system user, so that it *can't* read the other's files. Too invasive for a desktop app.
- Giving each agent its own git worktree by itself. The rules now ask for it; doing it in the app needs merging too.
- Letting Codex's commands use the network without a review. That removes a safety check, so it is the user's choice.
