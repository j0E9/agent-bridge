# Tests of the idea search and the Build changes (v1.16.0)

## With stand-ins for the AIs

`python tests/test_research.py` starts the app's own web server and replaces only the call to Claude, Codex or a model.
It needs no network and no sign-in, and runs on Windows, macOS and Linux with every build.

| What must hold | Test |
|---|---|
| Everyone gets the full original request, on its own, in a fresh session | `test_the_whole_search` |
| Nobody gets a teammate's findings before the step is over | `test_the_whole_search`, `test_nobody_moves_on_before_everyone_is_ready` |
| All reports are kept | `test_the_whole_search` |
| Questioning starts only when all reports are ready, with the right files | `test_the_whole_search` |
| Disagreement stays in the report | `test_disagreement_and_missing_evidence_stay_visible` |
| No evidence is not a rejection | the same, and `test_reads_verdicts` |
| It is finished only after all six steps, also when nothing was found | `test_nobody_moves_on_before_everyone_is_ready`, `test_nothing_found_is_allowed` |
| Stop, errors and closing the app lose nothing, and Continue works | `test_stop_and_continue`, `test_an_error_pauses_and_keeps_the_rest`, `test_closing_the_app_in_the_middle` |
| A missing result, and messages from the user in between | `test_a_missing_file`, `test_the_user_adds_something` |
| Long requests, waiting, sharing work, lost connections, rules | the tests in `Relay` |

Build and Discuss: the existing tests (`test_team`, `test_clis`, `test_pulls`, `test_attach`, `test_made`, `test_anywhere`)
passed before and after the change. One of them, `test_problems`, was changed: it now turns off the new second try after a lost connection.

## With the real Claude and Codex

One small run of each, on Windows, at low effort and with a request that asked for short steps:

- **Idea search:** all six steps in 6 minutes 40 seconds, ten turns, no repeats. It ended with three opportunities, each with a first test.
  The AIs disagreed about one (`SUPPORTED` and `UNVERIFIED`), and the report shows it as disputed. None was presented as a proven winner.
- **Build:** a small web page with tests, in 4 minutes 16 seconds. The first agent handed over a part after 11 seconds.
  The run showed a fault: news in a reply that ended with `[WAITING]` didn't reach the teammate, who asked for the same fix again.
  That is fixed and has a test with stand-ins; the real run wasn't repeated.

## Not tested

- A full-size search at normal effort, and how good its ideas are. One small run says little about quality.
- The search with a local or cloud model in the team, with real models. The code for them is covered only in part.
- Trying again after a real lost connection, and the 90-second reminder with real agents.
- The folders of the agents have random names and aren't mentioned to teammates, but they aren't locked.
