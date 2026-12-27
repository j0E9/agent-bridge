"""Finding ideas in steps: every AI searches on its own first, then they question each other's findings.

The app runs the steps, not the AIs: nobody sees a teammate's work before everyone has finished the step.
Each AI works in a private folder and a fresh session. When a step is over, its files are copied to the
project (research/<date>-<number>/) and to those who need them next. The agents themselves are run by the
lanes in bridge.py, so stopping, progress and accounts work as always. See docs/RESEARCH_WORKFLOW_DESIGN.md.
"""
import re
import secrets
import shutil
import threading
import time
from pathlib import Path

# who: "all" or "lead". gets: the steps whose files are handed out for it.
STEPS = [
    {"key": "discovery", "title": "Discover", "who": "all", "gets": [], "task": (
        "Search widely, on your own, for real problems and opportunities that fit the request. {angle} This is only where you "
        "start: follow anything promising outside it. Aim for 8 to 15 candidates from different areas unless the request "
        "says otherwise. For each: the problem, who has it, why it could be worth solving, and a first source. Don't reject "
        "candidates yet; note doubts next to them.")},
    {"key": "evidence", "title": "Collect evidence", "who": "all", "gets": [], "task": (
        "Take the best 4 to 7 candidates from your discovery.md and investigate them properly. For each write: the actual "
        "problem; who has it and how often; existing solutions; where those fall short; the evidence, with links; what it "
        "means for customers and the market; technical feasibility; unknowns and assumptions. Look for what speaks for it as "
        "hard as for what speaks against it. If one turns out weak, look for a better version of it before you drop it.")},
    {"key": "review", "title": "Question each other", "who": "all", "gets": ["evidence"], "task": (
        "Read your teammates' findings. For each of their candidates: weak assumptions, missing evidence, competitors they "
        "missed, better alternatives, other customer groups, and how to make the opportunity stronger. Name good "
        "opportunities they overlooked, also ones that come from combining your findings. Neither accept nor reject "
        "anything just because a teammate did: check it, and say what you checked.")},
    {"key": "shortlist", "title": "Improve the best ideas", "who": "lead", "gets": ["evidence", "review"], "task": (
        "Combine the strongest evidence of the whole team into a shortlist of 3 to 6 opportunities, and develop each one "
        "further with the reviews. Give each a heading exactly like '## O1: Name', '## O2: Name'. For each cover: how bad "
        "and how frequent the problem is, demand, willingness to pay, competition, affordability, reliability, "
        "accessibility, technical difference, cost of a first experiment, and business potential. End with '## Left out': "
        "every other candidate with the reason. Only missing evidence is no reason to leave out a strong candidate: keep it "
        "and mark it UNVERIFIED.")},
    {"key": "challenge", "title": "Challenge the shortlist", "who": "all", "gets": ["shortlist"], "task": (
        "Test each opportunity in the shortlist on your own, as a critic who wants the user to spend their time well. Look "
        "for new evidence for and against it. Judge every one with a line exactly like\n"
        "VERDICT O1: SUPPORTED | main reason | link\n"
        "using SUPPORTED (good evidence for the problem and for room for a better solution), UNVERIFIED (promising or "
        "possible, but the evidence isn't there yet) or REJECTED (you found evidence against it; give its link, else it "
        "counts as UNVERIFIED). You may disagree with your teammates. Under each line add the strongest objection, and the "
        "cheapest test that would settle it.")},
    {"key": "final-report", "title": "Final report", "who": "lead", "gets": ["challenge"], "task": (
        "Write the final report for the user. Start with the answer: which opportunities are worth a next step, best first. "
        "For each on the shortlist: description, target customers, evidence of the problem, existing alternatives, the gap, "
        "technical approach, business potential, risks, how sure the evidence is, and the next experiment to validate it, "
        "with its cost. Follow verdicts.md, and show where the team disagrees instead of smoothing it over. Don't "
        "manufacture a winner. The user doesn't see the files in `team`, so say what is in them instead of naming them. "
        "If nothing is well supported, say so plainly, and still give the strongest unverified leads, "
        "what each one lacks, and the cheapest first test. If the user asked for files with certain names, put them in a "
        "folder named 'deliver' inside your folder. If the request also asks for something that comes after finding ideas, such "
        "as building the best one, don't do that here: end your reply with the line [GO ON], and the team goes on with it.")},
]
LAST = len(STEPS) - 1
ANGLES = {
    "claude": "Start from the market side: customers, industries, daily work, and what people already pay for or complain about.",
    "codex": "Start from the technical side: what breaks, is slow, unreliable or too expensive, in engineering and operations.",
}
MORE_ANGLES = [
    "Start from people's daily life: accessibility, affordability, and groups that existing products forget.",
    "Start from operations and rules: costs, safety, new laws, supply and maintenance.",
    "Start from places and sectors that get little attention, such as small towns, small firms and public services.",
]
RULES = """You are {me}. You and {others} each research the request below for the user, through Agent Bridge. It goes in {n} steps. Agent Bridge starts each step when everyone has finished the one before. This is step {k} of {n}: {title}.

{task}

Rules:
- Work only in your own folder: {work}. Write the result to `{file}` there, in Markdown, complete enough for someone who can't ask you.
- {alone}
- The user's project is in {project}. You may read it for background, but change nothing there. Conclusions in older files there are not evidence.
- The request is in `request.md`. The user's own criteria count, also when they are strict. If it describes phases, file names or how to work together, leave that to these steps.
- Give a link for every important fact. Mark what you write as FACT (you opened the source), REPORTED (someone's experience), ESTIMATE or HYPOTHESIS. Never invent a source. If you can't look things up on the web, say so and mark it HYPOTHESIS.
- Not finding evidence is not evidence against something: call it UNVERIFIED. A competitor or an existing technology alone is no reason to reject either: something cheaper, simpler, more reliable or for a forgotten group can be a real opportunity, unless the user's request rules that out.
- Don't contact anyone, buy anything or ask the user questions: note open questions in the file.
- {reply}"""
GO_MARK = "[GO ON]"
REPLY = ("Your reply is shown to the user only, not to teammates. Write at most 120 plain words: what you found, "
         "and what surprised you. No [DONE], no notes to teammates.")
REPLY_LAST = ("Your reply is the final answer to the user, who may not be a specialist: plain words, about 300 words at most. "
              "Start with the answer, then the best opportunities with the main reason, the biggest doubt and the first "
              "step for each. Say where the team disagrees.")
REPLY_ONLY = "You can't write files. Give the whole result as your reply; Agent Bridge saves it as that file."
VERDICTS = ("SUPPORTED", "UNVERIFIED", "REJECTED")


def slug(name):
    return re.sub(r"[^\w]+", "-", name).strip("-").lower() or "ai"


def needed(run):
    return run["team"] if STEPS[run["step"]]["who"] == "all" else [run["lead"]]


def angles(kinds):
    """A starting angle for each: {agent: text}. kinds: {agent: "claude", "codex" or "llm"}."""
    out, left = {}, list(MORE_ANGLES)
    first = {k: next((a for a in kinds if kinds[a] == k), None) for k in ANGLES}
    for a, kind in kinds.items():
        if first.get(kind) == a:
            out[a] = ANGLES[kind]
        else:
            out[a] = left.pop(0) if left else MORE_ANGLES[len(out) % len(MORE_ANGLES)]
    return out


def opportunities(shortlist):
    """{"O1": "Name", ...} from the headings of the shortlist."""
    return {i.upper(): name.strip(" *:") for i, name in re.findall(r"(?mi)^#{1,4}\s*\**(O\d+)\b[\s:.*–—-]*(.*)$", shortlist)}


def judge(text):
    """{"O1": (verdict, reason)}. A rejection without a source counts as unverified."""
    out = {}
    for i, verdict, why in re.findall(r"(?mi)^\W*VERDICT\s+(O\d+)\W+(SUPPORTED|UNVERIFIED|REJECTED)\b[\s|:*–—-]*(.*)$", text):
        verdict, why = verdict.upper(), why.strip()
        if verdict == "REJECTED" and not re.search(r"https?://", why):
            verdict, why = "UNVERIFIED", (why + " (wanted to reject it, but gave no source)").strip()
        out[i.upper()] = (verdict, why)
    return out


def verdict_table(ideas, said):
    """What each AI concluded, as Markdown. said: {name: judge(...)}. Rejected only if everyone rejects it."""
    names = list(said)
    rows = [f"| Opportunity | Together | {' | '.join(names)} |", "|---" * (len(names) + 2) + "|"]
    cell = lambda s: re.sub(r"\s+", " ", s).replace("|", "/")
    for i, title in ideas.items():
        each = [said[n].get(i, ("no verdict", "")) for n in names]
        kinds = {v for v, _ in each}
        together = kinds.pop() if len(kinds) == 1 else "DISPUTED"
        rows.append(f"| **{i}: {cell(title)}** | {together} | " + " | ".join(
            v + (f": {cell(why)}" if why else "") for v, why in each) + " |")
    return "\n".join(rows)


def view(p, worker):
    """What the page shows of the project's search."""
    run = p.get("research")
    if not run:
        return None
    status = run["status"]
    if status == "running" and not (worker and worker.open):  # the app was closed in the middle
        status = "stopped"
    return {"id": run["id"], "status": status, "step": run["step"], "titles": [s["title"] for s in STEPS],
            "needed": needed(run), "done": run["done"], "folder": run["folder"]}


class Steps:
    """The search of one project. app is the bridge module, worker the project's ProjectWorker."""

    def __init__(self, worker, app):
        self.worker, self.app, self.pid = worker, app, worker.pid
        self.lock = threading.RLock()

    # ---- what the user does

    def active(self):
        return any(x.job is not None and x.job.get("step") for x in list(self.worker.lanes.values()))

    def check_start(self, team, lane=None):
        if len(team) < 2:
            raise ValueError("Finding ideas in steps needs at least two AIs, so they can question each other. "
                             "Add one with Team, or choose Research.")
        if self.worker.open if lane is None else any(x.busy for x in list(self.worker.lanes.values()) if x is not lane):
            raise ValueError("The team is still working. Wait until it's done, or press Stop first.")

    def start(self, text, files, team, lane=None):
        """lane: the one whose agent asked for the search, and is about to end its turn."""
        with self.lock:
            self.check_start(team, lane)
            p = self.app.read_project(self.pid)
            top = Path(p["path"]) / "research"
            day = time.strftime("%Y-%m-%d")
            name = next(f"{day}-{n}" for n in range(1, 10000) if not (top / f"{day}-{n}").exists())
            (top / name).mkdir(parents=True)
            dirs = {}
            for a in team:  # a random name each: nobody can find a teammate's folder by guessing
                work = self.app.HOME / "research" / secrets.token_hex(8)
                work.mkdir(parents=True)
                (work / "request.md").write_text(text, encoding="utf-8")
                dirs[a] = str(work)
            run = {"id": secrets.token_hex(4), "status": "running", "step": 0, "done": [], "team": team,
                   "lead": self.worker.able(team), "request": text, "files": files or [], "extra": [], "sessions": {},
                   "dirs": dirs, "folder": f"research/{name}", "root": p["path"]}

            def save(q):
                q["research"] = run
                q.setdefault("research_dirs", []).extend(dirs.values())
            self.app.update_project(self.pid, save)
            self.launch(run)

    def resume(self):
        """Go on after a stop, an error or closing the app. Who had finished the step doesn't do it again."""
        with self.lock:
            run = self.state()
            if not run or run["status"] == "done":
                raise ValueError("There is no search to continue.")
            if self.worker.open:
                raise ValueError("The team is still working. Wait until it's done, or press Stop first.")
            gone = [self.app.name_of(a) for a in run["team"] if a not in self.app.AGENTS]
            if gone or not all(Path(d).is_dir() for d in run["dirs"].values()):
                raise ValueError(f"This search can't go on: {', '.join(gone) or 'its folder'} is gone. Start a new one.")
            run = self.save(status="running")
            if all(a in run["done"] for a in needed(run)):
                self.advance(run)
            else:
                self.launch(run, again=True)

    def tell(self, text, files):
        """The user writes during the search: those at work get it now, everyone gets it in the next steps."""
        with self.lock:
            run = self.save(add=("extra", {"text": text, "files": files or []}))
            got = {}
            sent = f"[From the user, while you are working]\n{text}{self.describe(files)}\n\n{self.app.LIVE_NOTE}"
            for a, lane in list(self.worker.lanes.items()):
                with lane.lock:
                    job = lane.job
                    if not job or not job.get("step"):
                        continue
                    steer = not job["holder"].get("stopped") and job["holder"].get("steer")
                    live = bool(steer and steer(sent, {"files": self.app.FILES.for_ai(self.pid, files)}))
                    if live:
                        job["seen"] = len(run["extra"])
                    got[a] = "live" if live else "queued"
            return got

    def pause(self, run_id=None):
        with self.lock:
            run = self.state()
            if run and run["status"] == "running" and run_id in (None, run["id"]):
                self.save(status="stopped")

    # ---- the steps

    def state(self):
        return (self.app.read_project(self.pid) or {}).get("research")

    def save(self, add=None, **new):
        def fn(p):
            p["research"].update(new)
            if add:
                p["research"][add[0]].append(add[1])
        self.app.update_project(self.pid, fn)
        return self.state()

    def describe(self, files):
        return self.app.attach.describe(self.app.FILES.for_ai(self.pid, files))

    def launch(self, run, again=False):
        step = STEPS[run["step"]]
        who = [a for a in needed(run) if a not in run["done"]]
        self.app.add_message(self.pid, "bridge", "user", f"Step {run['step'] + 1} of {len(STEPS)}: {step['title']}. "
                             + (f"{self.app.name_of(who)} {'work' if len(who) > 1 else 'works'} on it"
                                + (", each alone." if len(who) > 1 else ".")), kind="info")
        for a in who:
            job = self.app.new_job("user", run["request"], False, "research")
            job.update(step=run["id"], again=again)
            self.worker.lane(a).put(job)

    def prompt(self, run, agent, again):
        app, step = self.app, STEPS[run["step"]]
        others = [app.name_of(a) for a in run["team"] if a != agent]
        kinds = {a: app.spec_of(a)["kind"] for a in run["team"]}
        given = [f.name for f in sorted((Path(run["dirs"][agent]) / "team").glob("*.md"))] if step["gets"] else []
        reader = kinds[agent] == "llm" and app.abilities(agent) == app.ACCESS["read"]
        system = RULES.format(
            me=app.name_of(agent), others=" and ".join(others), n=len(STEPS), k=run["step"] + 1, title=step["title"],
            task=step["task"].replace("{angle}", angles(kinds)[agent]), work=run["dirs"][agent], file=step["key"] + ".md",
            project=app.read_project(self.pid)["path"],
            alone=("From your teammates you have these files in the folder `team`: " + ", ".join(given) + ". " if given else "")
            + "Nobody sees your work on this step until everyone is done, and you don't see theirs: don't look for it.",
            reply=REPLY_ONLY if reader else REPLY_LAST if run["step"] == LAST else REPLY)
        parts = []
        if run["step"] == 0 or again:
            parts.append(f"[From the user]\n{run['request']}{self.describe(run['files'])}")
        if run["extra"]:
            parts.append("[The user added during the search]\n" + "\n\n".join(
                x["text"] + self.describe(x["files"]) for x in run["extra"]))
        if again:
            parts.append("You were interrupted in this step. Look at what is already in your folder, and finish the step.")
        return system, "\n\n".join(parts) or f"Do step {run['step'] + 1} now."

    def handle(self, lane, job):
        """One agent's turn in a step. Called by its lane."""
        run = self.state()
        if not run or run["id"] != job["step"] or run["status"] != "running":
            return
        try:
            self.turn(lane, job, run)
        except Exception:
            self.pause(run["id"])  # nothing goes on without this agent's part; the others' work is kept
            raise

    def turn(self, lane, job, run):
        app, agent, step = self.app, lane.agent, STEPS[run["step"]]
        p, work = app.read_project(self.pid), Path(run["dirs"][agent])
        project = {**p, "path": str(work), "also": p["path"], "also_in": [], "sessions": {agent: run["sessions"].get(agent)}}
        job["seen"] = len(run["extra"])
        files = run["files"] if run["step"] == 0 or job["again"] else []
        job["holder"].update(mode="research", files=app.FILES.for_ai(self.pid, files),
                             late=lambda _: job.update(seen=job["seen"] - 1))  # a message that came just too late
        system, message = self.prompt(run, agent, job["again"])
        asked = False
        while True:
            try:
                reply = lane.ask(project, system, message, job)
            finally:
                sid = project["sessions"].get(agent)
                if sid:
                    app.update_project(self.pid, lambda q: q["research"]["sessions"].update({agent: sid}))
            if job["holder"].get("stopped"):
                raise RuntimeError("Stopped.")
            problem, needed_file = self.missing(run, agent, step, work, reply)
            if problem and asked:
                if needed_file:
                    raise RuntimeError(f"{app.name_of(agent)} didn't deliver {step['key']}.md. Press Continue to let it try again.")
                problem = None  # not perfect, but what it wrote is worth keeping
            if problem:
                asked, message = True, f"[From Agent Bridge]\n{problem}"
                continue
            with self.lock:
                extra = self.state()["extra"]
                if run["step"] < LAST or len(extra) <= job["seen"]:
                    break
                # There is no later step to give this to.
                message = "[From the user]\n" + "\n\n".join(x["text"] + self.describe(x["files"]) for x in extra[job["seen"]:])
                job["seen"] = len(extra)
        go_on = run["step"] == LAST and GO_MARK in reply
        for mark in (app.DONE_MARK, app.WAIT_MARK, app.ANSWER_MARK, GO_MARK):
            reply = reply.replace(mark, "").strip()
        if run["step"] == LAST:
            self.deliver(run, work)
            reply += f"\n\nThe full report: `{run['folder']}/final-report.md`"
            answer = app.add_message(self.pid, agent, "user", reply, made=self.worker.made(lane, reply), step="final")
            self.worker.ends.append(answer)
        else:
            app.add_message(self.pid, agent, "user", reply or f"Finished: {step['title']}.", step=step["key"])
        self.finished(run["id"], agent)
        if go_on:  # finding ideas was only the first part of the request
            self.worker.budget(None, "auto")
            lane.put(app.new_job("bridge", app.GO_ON.format(report=f"{run['folder']}/final-report.md", text="\n\n".join(
                [run["request"], *(x["text"] for x in self.state()["extra"])])),
                                 True, "auto", how="decide", group=run["team"]))

    def missing(self, run, agent, step, work, reply):
        """(what is wrong with the result or None, whether the step can't go on like that)"""
        name = step["key"] + ".md"
        file = work / name
        text = file.read_text(encoding="utf-8", errors="replace").strip() if file.is_file() else ""
        reader = self.app.spec_of(agent)["kind"] == "llm"
        if len(text) < 40 and len(reply) >= (40 if reader else 600):  # it gave the result as its reply
            text = reply
            file.write_text(reply, encoding="utf-8")
        if len(text) < 40:
            return f"`{name}` isn't in your folder ({work}). Write your result for this step to it now.", True
        if step["key"] == "evidence" and not re.search(r"https?://", text):
            return f"`{name}` has no links. Add the source of each important fact, or say in it that you couldn't look them up.", False
        if step["key"] == "shortlist" and not opportunities(text):
            return f"Give each opportunity in `{name}` a heading like '## O1: Name'. The next step needs them.", False
        if step["key"] == "challenge":
            left = [i for i in opportunities(self.published(run, "shortlist")) if i not in judge(text)]
            if left:
                return f"`{name}` has no line like 'VERDICT {left[0]}: UNVERIFIED | reason | link' for {', '.join(left)}. Add them.", False
        return None, False

    def file_for(self, run, key, agent):
        """Where a result is kept in the project."""
        k = next(i for i, s in enumerate(STEPS) if s["key"] == key)
        folder = Path(run.get("root") or self.app.read_project(self.pid)["path"]) / run["folder"]
        if k == LAST:
            return folder / "final-report.md"
        names = [slug(self.app.name_of(a)) for a in run["team"]]
        name = slug(self.app.name_of(agent))
        return folder / f"{k + 1}-{key}-{name if names.count(name) < 2 else name + '-' + agent}.md"

    def published(self, run, key):
        f = self.file_for(run, key, run["lead"])
        return f.read_text(encoding="utf-8", errors="replace") if f.is_file() else ""

    def finished(self, run_id, agent):
        with self.lock:
            run = self.state()
            if not run or run["id"] != run_id or agent in run["done"]:
                return
            run = self.save(add=("done", agent))
            if run["status"] == "running" and all(a in run["done"] for a in needed(run)):
                self.advance(run)

    def advance(self, run):
        """Everyone has finished: keep the results in the project, hand them out and start the next step."""
        step = STEPS[run["step"]]
        if run["step"] == LAST:
            self.save(status="done")
            return
        for a in needed(run):
            target = self.file_for(run, step["key"], a)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(Path(run["dirs"][a]) / f"{step['key']}.md", target)
        run = self.save(step=run["step"] + 1, done=[])
        nxt = STEPS[run["step"]]
        for a in needed(run):
            box = Path(run["dirs"][a]) / "team"
            box.mkdir(exist_ok=True)  # what it got for earlier steps stays
            for key in nxt["gets"]:
                for b in run["team"]:
                    f = self.file_for(run, key, b)
                    if f.is_file() and (b != a or nxt["who"] == "lead"):
                        shutil.copyfile(f, box / f.name)
            if nxt["key"] == "challenge" and a == run["lead"]:
                f = self.file_for(run, "shortlist", a)
                shutil.copyfile(f, box / f.name)
            if run["step"] == LAST:
                (box / "verdicts.md").write_text(self.table(run), encoding="utf-8")
        self.launch(run)

    def table(self, run):
        said = {}
        for a in run["team"]:
            f = self.file_for(run, "challenge", a)
            said[self.app.name_of(a)] = judge(f.read_text(encoding="utf-8", errors="replace")) if f.is_file() else {}
        return verdict_table(opportunities(self.published(run, "shortlist")), said)

    def deliver(self, run, work):
        """Put the final report in the project, with the verdicts as each AI gave them."""
        target = self.file_for(run, "final-report", run["lead"])
        target.parent.mkdir(parents=True, exist_ok=True)
        if (work / "deliver").is_dir():
            shutil.copytree(work / "deliver", target.parent, dirs_exist_ok=True,
                            ignore=lambda d, names: [n for n in names if (Path(d) / n).is_symlink()])
        text = (work / "final-report.md").read_text(encoding="utf-8", errors="replace").rstrip()
        target.write_text(f"{text}\n\n## What each AI concluded\n\nAdded by Agent Bridge from their own files. "
                          "UNVERIFIED means that evidence is missing, not that the idea is bad.\n\n" + self.table(run) + "\n",
                          encoding="utf-8")
