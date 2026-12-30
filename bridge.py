#!/usr/bin/env python3
"""Agent Bridge: one chat per project where a team of AIs talk to each other.

The team can be any mix of Claude Code, Codex and other models, local or cloud.
When you (or one agent) send a message to an agent, the bridge runs that agent
in the project's folder, or where you tell it to work (folders.py), continuing the same session each time: Claude and Codex through
their command-line tools, other models through llm.py.
With auto-relay on, each reply is passed to the next agent in the team until one of them
ends with [DONE], a limit you set is reached, or you press Stop.

Runs on Windows, macOS and Linux. Needs Python 3.9+ only; phone access (phone.py)
also needs the packages cryptography and segno.
Usage:  python bridge.py            then open http://127.0.0.1:8765
"""
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

import anywhere
import attach
import clis
import folders
import keys
import llm
import made
import phone
import pulls
import research
import skills

HOME = Path(os.environ.get("AGENT_BRIDGE_HOME", Path.home() / ".agent-bridge"))
PROJECTS_DIR = HOME / "projects"
CONFIG_FILE = HOME / "config.json"
# When packaged as a single executable (PyInstaller), bundled files live in _MEIPASS.
APP_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))


def read_version():
    for folder in (APP_DIR, Path(__file__).resolve().parent):
        try:
            return (folder / "VERSION").read_text(encoding="utf-8").strip()
        except OSError:
            pass
    return "0"


VERSION = read_version()


def version_key(v):
    """'1.2.0' -> (1, 2, 0); anything that isn't a number counts as 0."""
    return tuple(int(x) if x.isdigit() else 0 for x in str(v).split("."))

DEFAULT_CONFIG = {
    "host": "127.0.0.1",
    "port": 8765,
    "timeout_minutes": 30,
    # Extra arguments; change these if your CLI versions use different flags.
    "claude_args": ["--permission-mode", "acceptEdits"],
    "codex_new_args": ["--sandbox", "workspace-write"],
    "codex_resume_args": [],
    # Empty means the CLI's own default. Lower effort answers faster.
    "claude_model": "",
    "claude_effort": "",
    "codex_model": "",
    "codex_effort": "",
    # "auto": each command an agent runs is checked by the CLI's automatic reviewer
    # (Claude --permission-mode auto, Codex --approve-for-me), so agents can run tests.
    # "blocked": no reviewer; commands that need approval are refused.
    "commands": "auto",
    # Phone access: off until you turn it on in the app. See phone.py.
    "phone_access": False,
    "phone_host": "0.0.0.0",
    "phone_port": 8766,
    # The address of your own relay, to use the phone from any network. See anywhere.py.
    "phone_relay": "",
    # Where "Start something new" makes its folders. Empty: "Agent Bridge" in your home folder.
    "projects_folder": "",
    # Install Claude Code and Codex by itself, once, if they are missing. See clis.py.
    "auto_install": True,
    "auto_installed": [],
    # The AIs you added in the app, by id. Their keys are kept apart, see keys.py.
    "ais": {},
    # The skills you turned off, by name. See skills.py.
    "skills_off": [],
}
SETTING_KEYS = ("claude_model", "claude_effort", "codex_model", "codex_effort", "commands")
COMMANDS = ("auto", "blocked")


def without_flag(args, *names):
    """Drop a flag and its value (e.g. --sandbox workspace-write) from an argument list."""
    out, skip = [], False
    for a in args:
        if skip:
            skip = False
        elif a in names:
            skip = True
        elif not any(a.startswith(n + "=") for n in names):
            out.append(a)
    return out


def auto_commands():
    return CONFIG.get("commands", "auto") == "auto"
EFFORTS = {"claude": ("low", "medium", "high", "xhigh", "max"),
           "codex": ("minimal", "low", "medium", "high", "xhigh")}

CLIS = {"claude": "Claude", "codex": "Codex"}  # the two built-in agents, and what an added one can be based on
AGENTS = dict(CLIS)  # id -> name of every AI you can use now; load_agents() adds yours
ACCESS = {"read": "can read files", "edit": "can read and change files",
          "full": "can change files and run commands"}
DONE_MARK = "[DONE]"
ASK_MARK = "[ASK USER]"
WAIT_MARK = "[WAITING]"
FIND_MARK = "[FIND IDEAS]"  # the team wants the search in steps, see research.py
KEEP_MARK = "[KEEP RUNNING]"  # what it left running never ends by itself, such as a server
ANSWER_MARK = "[ANSWER]"  # done, and too small to be checked by a teammate
MODES = ("auto", "build", "research", "discuss")
MAKES = ("auto", "build", "research")  # modes in which the agents make files and check each other's work

PREAMBLE = """You are {me}, working on the project "{project}" in the folder {path}.
You are collaborating with {other} ({others_are}) and the user through Agent Bridge.
How it works:
- Each message you receive starts with who sent it: [From the user] or [From {other}].
- Your reply is shown to the user and, when auto-relay is on, sent to {other}.
- Keep replies short: say what you did or propose, which files you changed, and what you need from {other}.
- Put long documents (plans, reviews, reports) in a Markdown file in the project and give its path instead of pasting them.
- Don't edit files that {other} took; agree who edits what first.
- Each message also says the mode, Build or Discuss, with its rules. Follow the rules of the latest message.
"""

# Sent with every message so a change of mode takes effect at once.
MODE_RULES = {
    "build": (
        "[Mode: Build] The goal is finished, working code in the project, built together with {other}. "
        "Split the work with {other} so you never edit the same files, then write the code yourself. "
        "You and {other} can work at the same time: hand over an independent part early with a note (see below) "
        "instead of keeping {other} waiting for your reply. "
        "When both of you change code at the same time in a git project, each work on your own branch in your own git worktree "
        "next to the project, and leave the other's files and branches alone. "
        "Run the project's tests or build after your change and say what you ran and the result. If you can, also start the "
        "real program and use what you built the way the user will: passing tests alone don't show that it works. "
        "Review {other}'s latest change (for example with git diff) and fix or report real problems. "
        "Don't hand a plan to the user and stop: keep building. Make small choices yourself and mention them. "
        "Only if a decision truly needs the user (money, deleting data, deploying, a real product choice), "
        "end your reply with the line {ask} followed by one short question; the relay then waits for the user. "
        "Before you finish, go through the user's request point by point: build what is still missing instead of stopping at "
        "the first part, and name what you couldn't build or try, with the reason. A wide request such as 'add more "
        "features' means a full round of the most useful ones, not one or two. "
        "End with the line {done} only when the work is implemented, tested and reviewed."
    ),
    "research": (
        "[Mode: Research] The goal is a well-founded answer or a stronger idea for the user, worked out together with "
        "{other}. Take different angles, question each other's findings, look for weak points and improve the idea. "
        "Look up facts on the web if you can, and give the link of each source. Never invent a source, and say what is "
        "a guess. Not finding evidence is not evidence against an idea: call it unverified, not rejected, and say what would "
        "settle it. Collect the result in one Markdown file in the project: the answer or idea first, then the reasons, "
        "options, risks, next steps and sources. Agree who writes that file. Don't write software unless the user asks. "
        "Only if a decision truly needs the user, end your reply with the line {ask} followed by one short question. "
        "End with the line {done} only when the file is complete and its facts are checked."
    ),
    "discuss": (
        "[Mode: Discuss] Discuss and plan with {other}; don't change files unless the user asked you to. "
        "If you need the user to decide something, end your reply with the line {ask} followed by the question. "
        "When you need nothing more from {other}, end your reply with the line {done}."
    ),
}
# The user didn't choose: the team does, for each part of the work.
MODE_RULES["auto"] = (
    "[Mode: The team decides] You and {other} decide what the user's message needs: an answer, research, building, or several "
    "of these in the order that makes sense. Change over whenever the work needs it, for example research first, then build "
    "on what you found, then look up what is still open. Don't ask the user which. "
    "If the user only asks a question or wants an opinion, answer it, change no files, and end with the line " + ANSWER_MARK + ". "
    "But if they want the team to discuss something or give its ideas, get {other}'s own view first. " + ANSWER_MARK + " and "
    "{done} mean that you need nothing more from {other}, so never write them in a reply that asks {other} for something. "
    "Write or change software only if the user asks for something to be made, changed or fixed; if they only want an idea or "
    "facts, stop there and offer building as the next step. End with the line {done} only when every part is complete.\n"
    "For the parts where you build: " + MODE_RULES["build"].split("] ", 1)[1] + "\n"
    "For the parts where you research: " + MODE_RULES["research"].split("] ", 1)[1].replace(
        " Don't write software unless the user asks.", "") + "\n")
# Added in Build mode. The last line of the description tells pulls.py who opened it, also on another computer.
PULL_RULE = (
    " When code work is finished in a project that is on GitHub (`git remote -v` shows it), open a pull request for it, "
    "also if the user didn't mention one; being told not to merge or deploy is no reason to skip it. Skip it only if the "
    "user said no to pull requests or pushing. Work on your own branch, not on main. Commit only your own changes, never "
    "secrets, push, and run `gh pr create` with a title and description in plain words, ending with the line 'Created by "
    "{me} with Agent Bridge'. Each branch is opened by the one who made it, once: if it has an open pull request, just "
    "push. If the sandbox blocks a step, ask for permission to run it. Give the user the link, or say why there is none. "
    "Never merge unless the user asked for it.")
# "It works" is not "it is good": a team once delivered a page of bare forms as a premium app after 19 minutes.
QUALITY_RULE = (
    " When you build something people look at and use, such as an app, website or game, make it as good as the best known "
    "products of its kind; that it works is only the start. For a new one or a redesign: "
    "first look at two or three leading products and note what makes them good. Then write a short design plan in the "
    "project: who uses it, every screen and what is on it, the steps of each main task, colours, type, spacing, icons and "
    "movement. Build and polish the most important screen first; the others follow its style. "
    "Build what was asked for: a phone app is a real app with native or cross-platform app tools, not a website in a shell, "
    "unless the user agreed to that. "
    "Nothing may feel like a demo: no bare forms, no typing what can be picked, no invented numbers shown as real, no visible "
    "test buttons or technical words, and good empty, loading and error states. "
    "Run it on a real screen or emulator of the right size, take pictures of the main screens, look at them critically and "
    "improve them until you would pay for it. Save the final pictures in the project and name them in your report, so that "
    "the user sees them. Say plainly what is still simulated or missing. For a small change, or if the user "
    "wants a quick draft, only keep to the existing style.")
# Added when files may be made. {painter} says who can create pictures from a description.
MADE_RULE = (
    " If the user asks for a picture, video, PDF, document or other file, make the real file and save it in the project "
    "folder (copy it there if a tool puts it elsewhere). Look at the result before you say it is ready, and give its file "
    "name in your reply: Agent Bridge shows it to the user in the chat, with buttons to open and save it.{painter}"
    " If you work on an Android app and there is something new to try, build an APK that can be installed: a debug build is "
    "fine, always signed with the same key so that it installs over the last one. Leave it in the project folder and give its "
    "file name in your reply: Agent Bridge on the user's phone then shows an Install button under it. Tell the user to press "
    "that, not to copy the file or use a cable. "
    "If the Android build tools are missing, install them.")
REPLY_RULE = (
    "Write your reply for the user, who may not be a programmer: plain words, short sentences, about 250 words at "
    "most. Start with one sentence saying what works now or what you found. Then use only the headings that apply: "
    "'### What I built' (bullets: what each part does for the user, and its file), "
    "'### How it works' (only if the user needs it to understand or use the result: 2 or 3 sentences), "
    "'### Checked' (what you ran and the result), '### Next'. "
    "Technical details that only {other} needs go last, under '### For {other}'. "
    "Give the full report once, when the work is finished. Until then write 1 to 3 sentences on progress, plus "
    "'### For {other}' if needed: no diagram and no repeated sections. "
    "Most replies need no diagram. Add one only if the user asks for it, or if you built or explain software or a process "
    "whose parts work together in a way that words alone don't make clear. Never add one for pictures, videos, PDFs, "
    "documents or other files, for the steps you took, or for small changes, fixes and questions. A diagram is a ```mermaid "
    "code block, only 'flowchart TD' with at most 10 boxes and short plain labels. "
    "Put any long document in a Markdown file in the project and give its path.")
# Also sent with every message, so sessions started before this feature know it too.
LIVE_RULE = ("You may get new messages while you work, from the user or {other}. Take them into account right away "
             "along with your current task, without starting over. Never sleep or poll to wait for {other}: do "
             "something else useful, or if nothing is left, end your reply; you are called again as soon as "
             "{other} sends something. If you have nothing new and only wait for {other}, end with the line "
             "[WAITING] after one short sentence: that doesn't disturb {other}. If you do have something new for "
             "{other}, put it after a line that starts with {mark}.")
# The first task's "don't push" once held up every later task, although the user had moved on.
LATEST_RULE = ("The user's latest message counts most. A limit such as \"don't push\" holds for the task it was given with; "
               "in a new task follow the usual rules again, unless the user made it a general rule. Limits about money, "
               "live systems, deleting data or contacting people stay until the user lifts them. "
               "The user's request is the go-ahead for all of it: never stop halfway to ask whether to go on, and don't end with "
               "'shall I continue?'. Do the next step.")
HAND_OVER = ("[From Agent Bridge] You have worked alone for a while and {other} has nothing to do. If a part of this can be done "
             "at the same time, send it now with a line that starts with {mark}: the goal, the files, and what done means. "
             "Then go on with your part. If it really can't be split, just go on.")
NOTE_RULE = ("To send {other} a note without stopping, write a line that starts with {mark} before your next tool "
             "call; {other} gets it at once, even in the middle of its own work.")
TOGETHER = ("The user sent this to you and {other} at the same time, and {other} is starting on it now too. "
            "Work in parallel. Unless the user said who does what, first look briefly at the project, then send a "
            "{mark} note saying which parts and files you take. If your notes clash, {lead}'s split counts.")
LIVE_NOTE = ("(This arrived while you are working. If it changes the current task, adjust now. If it is something "
             "extra, do it as well. If it is a question, answer it in your reply. Don't drop the current task "
             "unless it says so.)")
# The user writes while they work: the one at work reads it at once, and it stays in the queue until somebody did it.
QUEUED = ("(This arrived while you are working, and is number {n} in the queue. Does it change, correct or ask about what you "
          "are doing now? Then act on it now and write a line [TOOK {n}]. If it is a separate task, don't start it: Agent "
          "Bridge gives it to you as the next step when this work is finished. Don't drop the current task unless it says so.)")
TOOK = re.compile(r"[ \t]*\[TOOK (\d+)\][ \t]*\n?")
NEXT = ("(The user wrote this while you worked on the task before. Now it is its turn. If it is already done, only say so in "
        "one sentence and end with the line " + ANSWER_MARK + ".)")
FREE = " (Number {n} in the queue. If you are free and it suits you, do it now and write a line [TOOK {n}]; else leave it for later.)"
DECIDE = ("The user sent this to the whole team and you are the first to read it, so you start: decide with the team who "
          "does what. If it is a quick question or suits one AI, simply answer it or hand it over. Otherwise send each "
          "teammate that can help a {mark} note right now, with the user's goal and a part of its own, and then do your "
          "part. For an idea or research, ask them for their own view or another angle too.")
# Added to DECIDE when the team chooses the mode.
FIND_RULE = (" If the user wants you to find startup ideas, products or problems worth solving, and not just a quick list, let "
             "Agent Bridge run its idea search: end your reply with a line that starts with " + FIND_MARK + " and then the "
             "user's wish and all their criteria from this chat. Every AI then searches alone first, and they question each "
             "other. It takes long, so use it only for that, don't start it twice for one request, and don't send notes before "
             "it. If the user also wants the idea built, you go on with that afterwards.")
CHECK_IN = ("[From Agent Bridge] The team has exchanged many messages. Compare the user's request with what is done: do what is "
            "missing, and don't discuss finished things again. If nothing is missing, end with {done}.")
CLOSING = ("The team has reached its limit of messages, so this is the last turn. Write the final report for the user now: what "
           "is finished and how to use it, what is missing, and the best next step. Don't start new work, and don't ask "
           "whether to go on.")
TAKE_OVER = ("{who} can't go on right now, so its work is yours. Look at what it already did in the project, then finish it. "
             "Don't hand anything to {who}. This is the message it was working on:\n\n{text}")
RESTED = ("[From Agent Bridge] The message below waited until you could work again, because a usage limit was used up. "
          "Check what is already done, by you or by others, then go on.\n\n")
GO_ON = ("The idea search is finished. The report is in {report}. Now go on with the rest of the user's request, the part that "
         "comes after finding ideas. If the user left the choice to you, take the best supported idea and say why; if they "
         "want to choose, ask them. The request was:\n\n{text}")
ONLY_YOU = "The user asked only you: do this yourself, without waiting for or handing work to the others."
LIVE_TEAM = "(The user wrote this to the whole team. If it concerns a teammate's part, send that teammate a note.)"
# The one who checks a finished app is its first strict customer.
STRICT = ("If it has screens, also use it on a real screen or emulator as a strict paying customer who knows the best apps of "
          "this kind: go through every screen, and send back whatever looks cheap, unfinished, confusing or like a demo, with "
          "the exact change you want. Working buttons are not enough. ")
# A reply that asks a teammate for something, but is marked as finished.
JOIN_IN = ("(From Agent Bridge: {who} asks you for this before the user gets the answer. The user hasn't seen {who}'s part as "
           "the answer yet. Do what is asked, and give your own view, also where you disagree. Then write one complete answer for "
           "the user that joins the best of both, and end with {done}.)")
CONFIRM_RESEARCH = ("{who} says the research is finished. Check it yourself: read the file, open the important sources and "
                    "look for mistakes, gaps and weak arguments. If it holds, reply with the final summary for the user: the "
                    "answer or idea, the main reasons, what is uncertain, and the file's path. End with {done}. "
                    "Check rejections as strictly as recommendations: missing evidence makes an idea unverified, not bad. "
                    "If not, fix it or say exactly what is missing.")
CONFIRM_AUTO = ("{who} says the work is finished. Check it yourself: for software look at the changes and run the tests, for "
                "research open the important sources and look for mistakes. Missing evidence makes an idea unverified, not bad. "
                + STRICT + "Go through the user's request point by point: is anything missing? If you agree, reply with the final summary "
                "for the user, in the format above, with the paths of the files and the links of pull requests. End with {done}. "
                "If not, fix it or say exactly what is missing.")
CONFIRM_DONE = ("{who} says the work is finished. Check it yourself (look at the changes and run the tests). " + STRICT +
                "Go through the user's request point by point: is anything missing? "
                "If you agree, reply with the final summary for the user, in the format above: everything the team built, "
                "how to use it, and the links of the pull requests. If the "
                "project is on GitHub, follow the Build rules for missing pull requests. Respect requests to skip pushing or pull requests. End with {done}. "
                "If not, fix it or say exactly what is missing.")


def split_ask(reply):
    """Return (question, reply) when the reply ends with an [ASK USER] question, else (None, reply)."""
    idx = reply.rfind(ASK_MARK)
    if idx == -1:
        return None, reply
    question = reply[idx + len(ASK_MARK):].strip()
    if not question or len(question) > 1500:
        return None, reply
    return question, reply

# For an agent that works without teammates.
SOLO_PREAMBLE = """You are {me}, an AI coding agent working on the project "{project}" in the folder {path}.
You talk with the user through Agent Bridge. Your reply is shown to the user.
Each message also says the mode, Build or Discuss, with its rules. Follow the rules of the latest message.
"""
SOLO_RULES = {
    "build": ("[Mode: Build] The goal is finished, working code in the project. Make the changes yourself, then check them "
              "if you can. Make small choices yourself and mention them. "),
    "research": ("[Mode: Research] The goal is a well-founded answer or a stronger idea. Look up facts on the web if you can, "
                 "give the link of each source, never invent one, and say what is a guess. Collect the result in one Markdown "
                 "file in the project: the answer or idea first, then reasons, options, risks, next steps and sources. "),
    "discuss": "[Mode: Discuss] Discuss and plan; don't change files unless the user asked you to. ",
}
SOLO_RULES["auto"] = ("[Mode: You decide] Decide what the user's message needs: an answer, research, building, or several of these. "
                      "Change over whenever the work needs it, without asking. If the user only asks a question, just answer and "
                      "change no files. For building: " + SOLO_RULES["build"].split("] ", 1)[1]
                      + "For research: " + SOLO_RULES["research"].split("] ", 1)[1])
SOLO_ASK = "If a decision truly needs the user, end your reply with the line {ask} followed by one short question. "
SOLO_LIVE = ("You may get new messages from the user while you work. Take them into account right away along with your "
             "current task, without starting over.")

# For Claude: Agent Bridge waits for its background commands, so that it can go on with their result.
KEEP_RULE = ("If you leave something running that doesn't end by itself, such as the server of an app the user wants to try, "
             "write the line " + KEEP_MARK + " in your final reply, above any other closing mark. Else the user's next "
             "step waits until it ends. Don't write it for a job whose result you still need.")
STILL_RUNS = "Still running on the computer: {what}. It goes on until the computer is turned off or you ask {who} to stop it."

# Extra rules for teams of three or more, or with a plain model in them.
TEAM_RULE = ("[Team] You are {me}. Your teammates: {roster}. Give each part to the one who can do it. "
             "Your final reply goes to {next}; to have another teammate go next, start a line of it with "
             "[TO NAME] and what you want from them. You can name more than one; they then work at the same time.")
MISSED = "[Said in the team since your last turn, for your information]\n{text}\n\n"


# Plain models get shorter rules: long ones make small models forget their tools.
PLAIN_RULES = """You are {me}, an AI coding agent. You work on the project "{project}" for the user, through Agent Bridge.
{team}
How to work:
1. Look at the project's files with your tools before you answer.
2. {work}
3. Then write a short reply for the user, who may not be a programmer: first what works now or what you found, then which files you changed. Only say what you really did. {diagram}
Decide small things yourself. {check}Only for a decision that is really the user's (money, deleting data, what the product should do), end your reply with the line {ask} and one short question.
{done}"""
PLAIN_DIAGRAM = ("Add a diagram only if the user asks for one or can't understand how the software or process works without "
                 "it, never for pictures, documents or small changes: a ```mermaid code block (only 'flowchart TD', at most "
                 "10 boxes).")
PLAIN_WORK = {"build": "Make the changes yourself with your tools. A change exists only if a tool made it.",
              "research": "This is research or an idea to develop, not programming. Give your own view, reasons, weak points and "
                          "improvements. You can't look things up on the web: say so when a fact needs checking, and never "
                          "invent a source. Write to the project's Markdown files only if that is your part.",
              "discuss": "This is a discussion: don't change anything, give your view and your reasons."}
PLAIN_WORK["auto"] = ("Decide what the message needs. A question: just answer, change nothing. Something to make, change or fix: do "
                      "it yourself with your tools; a change exists only if a tool made it. Research or an idea: give your view, "
                      "reasons and weak points, say what needs checking, and never invent a source.")
PLAIN_DONE = {"auto": "When the whole task is finished and checked, end your reply with the line {done}.",
              "build": "When the whole task is finished and checked, end your reply with the line {done}.",
              "research": "When the result is complete and checked, end your reply with the line {done}.",
              "discuss": "When you need nothing more from your teammates, end your reply with the line {done}."}
ANSWER_IT = ("(From Agent Bridge: this question hasn't been shown to the user as one. Answer it or do what is needed yourself. "
             "Only if it is really the user's decision, end your reply with {ask} and the question.)")
LOCAL = [k for k, v in llm.SERVICES.items() if v.get("local")]
FACTS = "(Agent Bridge checked: {who} {what} in this turn.)"


def note_mark(agent):
    return f"[TO {agent.upper()}]"


def split_notes(text, names):
    """The notes in a piece of text: [(name, note)] for everything after a line that starts with [TO NAME]."""
    marks = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
    parts = re.split(r"(?mi)^\s*\**\[TO (" + marks + r")\]\**:?", text)
    known = {n.upper(): n for n in names}
    return [(known[a.upper()], t.strip()) for a, t in zip(parts[1::2], parts[2::2]) if t.strip()]


STORE_LOCK = threading.Lock()


def load_config():
    HOME.mkdir(parents=True, exist_ok=True)
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_FILE.exists():
        try:
            cfg.update(json.loads(CONFIG_FILE.read_text(encoding="utf-8")))
        except Exception as e:  # keep defaults on a broken file
            print(f"Warning: could not read {CONFIG_FILE}: {e}")
    else:
        CONFIG_FILE.write_text(json.dumps(DEFAULT_CONFIG, indent=2), encoding="utf-8")
    return cfg


CONFIG = load_config()
KEYS = keys.Keys(HOME / "keys.json")
FILES = attach.Files(HOME / "files")
SKILLS = skills.Skills(APP_DIR / "skills", HOME / "skills", lambda: CONFIG["skills_off"])
SKILLS.install()


def load_agents():
    """Bring AGENTS up to date with the AIs in the settings."""
    now = dict(CLIS)
    now.update({k: a["name"] for k, a in CONFIG["ais"].items() if not a.get("removed")})
    AGENTS.update(now)
    for k in [k for k in AGENTS if k not in now]:
        del AGENTS[k]


load_agents()


def spec_of(agent):
    """What an agent is: {"kind": "claude", "codex" or "llm", "model", ...}."""
    if agent in CLIS:
        return {"kind": agent, "model": CONFIG.get(agent + "_model"), "effort": CONFIG.get(agent + "_effort")}
    return CONFIG["ais"][agent]


def account_of(agent):
    """Which sign-in a Claude or Codex uses: its own, or the computer's."""
    spec = spec_of(agent)
    return agent if spec.get("own_account") else spec["kind"]


def own_accounts():
    return {k: {"kind": a["kind"], "name": a["name"]} for k, a in CONFIG["ais"].items()
            if a.get("own_account") and not a.get("removed")}


def abilities(agent):
    spec = spec_of(agent)
    access = "full" if spec["kind"] in CLIS else spec.get("access", "read")
    return ACCESS["edit" if access == "full" and not auto_commands() else access]


def team_of(p):
    """The agents that work on a project, in the order they take turns."""
    team = [a for a in p.get("team") or list(CLIS) if a in AGENTS]
    return team or list(CLIS)


# ---------------------------------------------------------------- storage

def project_file(pid):
    return PROJECTS_DIR / f"{pid}.json"


def read_project(pid):
    f = project_file(pid)
    if not f.exists():
        return None
    for attempt in range(20):
        try:
            return json.loads(f.read_text(encoding="utf-8"))
        except PermissionError:  # Windows: the file is being replaced at this moment
            if attempt == 19:
                raise
            time.sleep(0.05)


def write_project(p):
    PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
    tmp = project_file(p["id"]).with_suffix(".tmp")
    tmp.write_text(json.dumps(p, indent=2, ensure_ascii=False), encoding="utf-8")
    for attempt in range(20):
        try:
            return os.replace(tmp, project_file(p["id"]))
        except PermissionError:  # Windows: the page is reading the file at this moment
            if attempt == 19:
                raise
            time.sleep(0.05)


def projects_folder():
    return Path(CONFIG.get("projects_folder") or Path.home() / "Agent Bridge").expanduser()


def choose_folder(text):
    """The folder the user typed for new projects. Only the default one may not exist yet."""
    raw = str(text).strip().strip('"').strip("'").strip()
    if not raw:
        return projects_folder()
    folder = Path(raw).expanduser()
    if not folder.is_absolute():
        raise ValueError(f"Give the full folder path, for example {Path.home() / 'Projects'}")
    folder = Path(os.path.abspath(folder))
    if folder != projects_folder() and not folder.is_dir():
        raise ValueError(f"This folder doesn't exist: {folder}")
    return folder


def new_folder(name, inside=None):
    """Make a new, empty folder for a project and return its path."""
    inside = inside or projects_folder()
    base = " ".join(re.sub(r"[^\w .-]", " ", name).split())[:50].strip(" .-") or "New project"
    if re.fullmatch(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?", base):  # Windows keeps these names for itself
        base = "Project " + base
    for n in range(1, 1000):
        folder = inside / (base if n == 1 else f"{base} {n}")
        try:
            folder.mkdir(parents=True)
            return str(folder)
        except FileExistsError:
            pass
    raise OSError("too many folders with this name")


def list_projects():
    PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
    out = []
    for f in sorted(PROJECTS_DIR.glob("*.json")):
        try:
            p = json.loads(f.read_text(encoding="utf-8"))
            out.append({"id": p["id"], "name": p["name"], "path": p["path"]})
        except Exception:
            pass
    return out


def update_project(pid, fn):
    with STORE_LOCK:
        p = read_project(pid)
        if p is None:
            return None
        fn(p)
        write_project(p)
        return p


def note_pull(pid, url, agent):
    """Remember which AI opened this pull request."""
    update_project(pid, lambda p: p.setdefault("pulls", {}).setdefault(url, agent))


def noted_pulls():
    """Who opened which pull request, from all projects: two can use the same folder."""
    out = {}
    for item in list_projects():
        out.update((read_project(item["id"]) or {}).get("pulls") or {})
    return out


def add_message(pid, sender, to, text, kind="message", live=False, changed=None, first=None, files=None, made=None, step=None):
    msg = {"n": 0, "time": time.time(), "from": sender, "to": to, "text": text, "kind": kind}
    if live:
        msg["live"] = True  # reached an agent in the middle of its work
    if files:
        msg["files"] = files
    if made and made[0]:
        msg["made"] = made[0]  # files the AIs made for the user
        if made[1]:
            msg["made_more"] = made[1]
    if step:
        msg["step"] = step  # part of a search in steps, see research.py
    if first:
        msg["first"] = first  # who reads a message to the whole team first
    if changed is not None:
        msg["changed"] = list(changed)  # the files a plain model really changed

    def fn(p):
        msg["n"] = len(p["messages"]) + 1
        p["messages"].append(msg)

    update_project(pid, fn)
    return msg


# ---------------------------------------------------------------- agents

def find_cli(name):
    path = shutil.which(name)
    if not path:
        raise RuntimeError(
            f"{CLIS.get(name, name)} isn't installed yet. On the computer, press Install {CLIS.get(name, name)} "
            f"at the top left of Agent Bridge."
        )
    return path


def kill_tree(proc):
    """Stop a CLI and everything it started. `claude` and `codex` are often small launchers,
    so killing only the process we started would leave the agent itself running."""
    if proc.poll() is not None:
        return
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True,
                           timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            os.killpg(proc.pid, signal.SIGKILL)  # run_cli() gives each CLI its own process group
    except (OSError, subprocess.SubprocessError):
        pass
    if proc.poll() is None:
        proc.kill()


def children(pid):
    """The programs that this one started itself (Windows)."""
    import ctypes
    from ctypes import wintypes

    class Entry(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD),
                    ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
                    ("parent", wintypes.DWORD), ("priority", wintypes.LONG), ("flags", wintypes.DWORD),
                    ("exe", wintypes.WCHAR * 260)]
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    for name in ("Process32FirstW", "Process32NextW"):
        getattr(k, name).argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    snap, e, out = k.CreateToolhelp32Snapshot(2, 0), Entry(), []
    e.size = ctypes.sizeof(Entry)
    more = k.Process32FirstW(snap, ctypes.byref(e))
    while more:
        if e.parent == pid:
            out.append(e.pid)
        more = k.Process32NextW(snap, ctypes.byref(e))
    k.CloseHandle(snap)
    return out


def leave_running(proc):
    """End a CLI, but not what it started, such as the server of the app it built."""
    if proc.poll() is not None:
        return
    # From npm, claude is a .cmd file: a launcher with the real program below it.
    if sys.platform == "win32" and str(proc.args[0]).lower().endswith((".cmd", ".bat")):
        for pid in children(proc.pid):
            subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, timeout=15,
                           creationflags=subprocess.CREATE_NO_WINDOW)
    if proc.poll() is None:
        proc.kill()


def output_of(proc):
    """The output lines of a CLI until it ends. A server that it left running can hold the output open
    long after the CLI itself has ended, so its end is not the only sign."""
    lines, ended = queue.Queue(), None

    def read():
        try:
            for line in proc.stdout:
                lines.put(line)
        except (OSError, ValueError):
            pass
        lines.put(None)

    threading.Thread(target=read, daemon=True).start()
    while True:
        try:
            line = lines.get(timeout=1)
        except queue.Empty:
            if ended:  # it has ended, and all it said has been read
                return
            line = ""
        if line is None:
            return
        if line:
            yield line
        if ended is None and proc.poll() is not None:
            ended = time.monotonic()
        if ended and time.monotonic() - ended > 10:  # what still comes is from the server
            return


def run_cli(cmd, prompt, cwd, proc_holder, on_event=None, keep_open=False, env=None):
    """Run a CLI, feeding the prompt on stdin. Each JSON line of output is passed to
    on_event as it arrives, so the user sees what the agent is doing.
    There is no limit on the total time: a run is stopped only after timeout_minutes without any output.
    With keep_open, stdin stays open: proc_holder["write"](text) sends more input until proc_holder["close"]()."""
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(
        cmd, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
        env=env or clis.clean_env(), **kwargs,
    )
    proc_holder["proc"] = proc
    err_parts, timed_out, finished = [], threading.Event(), threading.Event()
    limit = CONFIG["timeout_minutes"] * 60
    last_output = time.monotonic()

    stdin_lock = threading.Lock()

    def write(text):
        with stdin_lock:
            try:
                proc.stdin.write(text)
                proc.stdin.flush()
                return True
            except (OSError, ValueError):  # it has exited, or stdin is closed
                return False

    def close():
        with stdin_lock:
            try:
                proc.stdin.close()
            except OSError:
                pass

    def feed():
        write(prompt)
        if not keep_open:
            close()

    proc_holder["write"], proc_holder["close"] = write, close
    if proc_holder.get("stopped"):  # Stop was pressed while the CLI was starting
        kill_tree(proc)

    def watch():
        while True:
            if proc_holder.get("patient"):  # it only waits for a long job, which says nothing
                if finished.wait(5):
                    return
                continue
            left = last_output + limit - time.monotonic()
            if left <= 0:
                timed_out.set()
                kill_tree(proc)
                return
            if finished.wait(left):
                return

    err_thread = threading.Thread(target=lambda: err_parts.extend(iter(proc.stderr.readline, "")), daemon=True)
    err_thread.start()
    threading.Thread(target=feed, daemon=True).start()
    threading.Thread(target=watch, daemon=True).start()
    lines = []
    try:
        for line in output_of(proc):
            last_output = time.monotonic()
            lines.append(line)
            if on_event:
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if isinstance(ev, dict):
                    try:
                        on_event(ev)
                    except Exception:
                        pass
                if proc_holder.get("left"):  # what goes on may hold the output open, so don't wait for its end
                    time.sleep(2)  # so it can save the conversation
                    leave_running(proc)
                    break
        proc.wait()
    finally:
        finished.set()
        proc_holder["proc"] = None
    err_thread.join(timeout=5)
    if timed_out.is_set():
        raise RuntimeError(f"Timed out: no activity for {CONFIG['timeout_minutes']} minutes.")
    return proc.returncode, "".join(lines), "".join(err_parts)


def short(s, n=90):
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[:n - 1] + "…"


def unwrap_shell(cmd):
    """Codex runs commands as `powershell -Command "..."` or `bash -lc '...'`; show the inner command."""
    for marker in ("-Command ", "-lc ", "-c "):
        i = cmd.find(marker)
        if i != -1:
            return cmd[i + len(marker):].strip().strip('"').strip("'")
    return cmd


def claude_activity(ev):
    if ev.get("type") != "assistant":
        return None
    for block in reversed((ev.get("message") or {}).get("content") or []):
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "tool_use":
            name, inp = block.get("name") or "tool", block.get("input") or {}
            if name == "Bash":
                return f"running {short(inp.get('command', ''))}"
            for key, verb in (("file_path", name.lower()), ("pattern", "searching"), ("query", "searching the web"),
                              ("url", "reading"), ("description", "")):
                if inp.get(key):
                    val = os.path.basename(inp[key]) if key == "file_path" else inp[key]
                    return f"{verb or name} {short(val)}".strip()
            return f"using {name}"
        if kind == "thinking":
            return "thinking"
        if kind == "text":
            return "writing its reply"
    return None


def claude_jobs(ev):
    """What Claude left running in the background, such as a long calculation: [{"name", "started"}]."""
    out = []
    for t in ev.get("tasks") or []:
        if isinstance(t, dict):
            at = t.get("start_time")
            out.append({"name": short(t.get("description") or "a command"), "started": at / 1000 if isinstance(at, (int, float)) else time.time()})
    return out


JOBS_OVER = 20  # seconds Claude gets to go on after its last long job ended


def finished_reply(text):
    """Is this the end of the work, so that there is no need to wait for what still runs in the background?"""
    return KEEP_MARK in text or text.rstrip().endswith((DONE_MARK, ANSWER_MARK)) or split_ask(text)[0] is not None


def codex_activity(ev):
    item = ev.get("item") or {}
    kind = item.get("type")
    if ev.get("type") == "item.started":
        if kind == "command_execution":
            return f"running {short(unwrap_shell(item.get('command', '')))}"
        if kind == "file_change":
            paths = [os.path.basename(c.get("path", "")) for c in item.get("changes") or [] if isinstance(c, dict)]
            return f"editing {short(', '.join(paths)) or 'files'}"
        if kind == "web_search":
            return f"searching the web {short(item.get('query', ''))}".strip()
        if kind == "mcp_tool_call":
            return f"using {item.get('tool') or 'a tool'}"
    if ev.get("type") == "item.completed":
        if kind == "reasoning":
            return "thinking"
        if kind == "agent_message" and item.get("phase") == "commentary":
            return short(item.get("text", ""))
    return None


def send_notes(proc_holder, text):
    if text and proc_holder.get("notes"):
        proc_holder["notes"](text)


def ask_claude(project, prompt, proc_holder, progress=None, agent="claude"):
    spec = spec_of(agent)
    args = CONFIG["claude_args"]
    if auto_commands():
        args = without_flag(args, "--permission-mode") + ["--permission-mode", "auto"]
    cmd = [find_cli("claude"), "-p", "--input-format", "stream-json", "--output-format", "stream-json",
           "--replay-user-messages", "--verbose", *args]
    if spec.get("model"):
        cmd += ["--model", spec["model"]]
    if spec.get("effort"):
        cmd += ["--effort", spec["effort"]]
    # It may read in any folder, except where keys are kept.
    cmd += ["--allowedTools", "WebSearch", "Read", "Glob", "Grep",
            "--disallowedTools", *(f"Read(~/{x})" for x in (
                ".ssh/**", ".aws/**", ".gnupg/**", ".claude/.credentials.json", ".codex/auth.json", ".agent-bridge/keys.json",
                ".agent-bridge/accounts/*/.credentials.json", ".agent-bridge/accounts/*/auth.json"))]
    # Attached files are outside the project; also for messages that arrive while it works.
    FILES.folder(project["id"]).mkdir(parents=True, exist_ok=True)
    cmd += ["--add-dir", str(FILES.folder(project["id"]))]
    if project.get("also"):  # it works in a folder of its own and reads the project's
        cmd += ["--add-dir", project["also"]]
    for d in [*(project.get("also_in") or []), project.get("installs")]:
        if d and os.path.isdir(d):
            cmd += ["--add-dir", d]
    sid = project["sessions"].get(agent)
    if sid:
        cmd += ["--resume", sid]

    unread = set()  # ids of the messages Claude hasn't started on

    def user_line(text):
        mid = str(uuid.uuid4())
        unread.add(mid)
        return json.dumps({"type": "user", "uuid": mid, "message": {
            "role": "user", "content": [{"type": "text", "text": text}]}}) + "\n"

    lock = threading.Lock()
    state = {"closed": False, "started": False, "text": "", "results": 0, "jobs": [], "waits": False}

    def show_jobs(waits):
        proc_holder["patient"] = bool(state["jobs"]) and waits
        if proc_holder.get("background"):
            proc_holder["background"](state["jobs"], waits)

    show_jobs(False)  # after a lost connection, those of the run before are gone

    def steer(text, job):
        """Give Claude another message while it works. False if it has just finished."""
        with lock:
            if state["closed"] or not proc_holder.get("write") or not proc_holder["write"](user_line(text)):
                return False
        if state["waits"]:  # it goes on now, also if its long job never ends
            state["waits"] = False
            show_jobs(False)
        return True

    def finish():
        with lock:
            state["closed"] = True
            proc_holder["close"]()

    def let_go():
        """The work is finished, but something it started never ends, such as a server: don't wait for that."""
        finish()
        proc_holder["left"] = [j["name"] for j in state["jobs"]]

    watch = pulls.Watcher(proc_holder.get("pull") or (lambda url: None))

    def on_event(ev):
        watch.event(ev)
        kind = ev.get("type")
        if ev.get("subtype") == "background_tasks_changed":
            waited = bool(state["jobs"]) and state["waits"]
            state["jobs"] = claude_jobs(ev)
            show_jobs(state["waits"])
            if waited and not state["jobs"]:  # it goes on with the result by itself; if it has nothing to add, that's the end
                n = state["results"]
                wait = threading.Timer(JOBS_OVER, lambda: finish() if state["results"] == n and state["waits"] else None)
                wait.daemon = True
                wait.start()
        elif kind in ("assistant", "result"):  # after its reply it waits for its jobs, then goes on
            state["waits"] = kind == "result"
            show_jobs(state["waits"])
        read = None
        if kind == "command_lifecycle" and ev.get("state") != "queued":
            read = ev.get("command_uuid")
        elif kind == "user" and ev.get("isReplay"):
            read = ev.get("uuid")
        if read:
            with lock:
                new = read in unread
                unread.discard(read)
            if new and state["started"] and progress:
                progress("read the new message")
            state["started"] = True
        if kind == "assistant":
            for block in (ev.get("message") or {}).get("content") or []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text":
                    state["text"] += block.get("text") or ""
                elif block.get("type") == "tool_use":  # that text wasn't the final reply: pass on its notes
                    send_notes(proc_holder, state["text"])
                    state["text"] = ""
        elif kind == "result":
            state["text"] = ""
            state["results"] += 1
            with lock:
                more = bool(unread) or ev.get("queued_turn_count")
            if more:
                # A message came in too late for this turn; Claude answers it in the next one.
                if proc_holder.get("interim"):
                    proc_holder["interim"]((ev.get("result") or "").strip())
                n = state["results"]
                wait = threading.Timer(30, lambda: finish() if state["results"] == n and unread else None)
                wait.daemon = True
                wait.start()
            elif state["jobs"] and finished_reply(ev.get("result") or ""):
                let_go()
            elif state["jobs"]:
                # It waits for them. Meanwhile the others get its reply, and it can still take messages: a job may never end.
                if proc_holder.get("interim"):
                    proc_holder["interim"]((ev.get("result") or "").strip())
            else:
                finish()
        what = claude_activity(ev)
        if what and progress:
            progress(what)

    proc_holder["steer"] = steer
    code, out, err = run_cli(cmd, user_line(prompt), project["path"], proc_holder, on_event, keep_open=True,
                             env=folders.env(project, SETUP.env(account_of(agent))))
    data = None
    for line in reversed(out.strip().splitlines()):
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if isinstance(ev, dict) and ev.get("type") == "result":
            data = ev
            break
    if not isinstance(data, dict):
        raise RuntimeError(f"Claude exited with code {code}.\n{(err or out).strip()[-2000:]}")
    if data.get("session_id"):
        project["sessions"][agent] = data["session_id"]
    text = data.get("result") or ""
    if data.get("is_error"):  # such as "Not logged in" or a reached limit: not a reply to pass on to the team
        raise RuntimeError(text.strip()[:2000] or f"Claude reported an error: {json.dumps(data)[:2000]}")
    return text.strip()


class CodexNotStarted(Exception):
    """The app server didn't get as far as starting the turn, so it is safe to use `codex exec` instead."""


def ask_codex(project, prompt, proc_holder, progress=None, agent="codex"):
    """`codex app-server` can take messages while Codex works; `codex exec` can't, so it is only the fallback."""
    extra = without_flag(CONFIG["codex_new_args"], "--sandbox", "-s") + list(CONFIG["codex_resume_args"])
    if not extra:  # extra arguments are written for `codex exec`
        try:
            return ask_codex_live(project, prompt, proc_holder, progress, agent)
        except CodexNotStarted as e:
            if proc_holder.get("stopped"):
                raise RuntimeError("Stopped.")
            print(f"codex app-server didn't start ({e}); using codex exec.")
    return ask_codex_exec(project, prompt, proc_holder, progress, agent)


def sandbox_arg(args):
    for i, a in enumerate(args):
        if a in ("--sandbox", "-s") and i + 1 < len(args):
            return args[i + 1]
        if a.startswith("--sandbox="):
            return a.split("=", 1)[1]
    return "workspace-write"


CODEX_WEB = ["-c", 'web_search="live"']  # search the live web instead of its stored copy


def codex_event(method, params):
    """An app-server notification in the form `codex exec --json` uses, for codex_activity()."""
    item = dict(params.get("item") or {})
    item["type"] = re.sub(r"[A-Z]", lambda m: "_" + m.group().lower(), item.get("type") or "")
    return {"type": method.replace("/", "."), "item": item}


def ask_codex_live(project, prompt, proc_holder, progress=None, agent="codex"):
    spec = spec_of(agent)
    lock = threading.Lock()
    st = {"thread": None, "turn": None, "done": False, "id": 10, "waiting": [], "asked": {},
          "text": "", "final": "", "error": None, "started": False}

    def send(obj):
        return proc_holder["write"](json.dumps(obj) + "\n")

    def user_input(text, files):
        return [{"type": "text", "text": text}] + [
            {"type": "localImage", "path": f["path"]} for f in files or [] if f["image"]]

    def send_steer(text, job):  # call with the lock held
        st["id"] += 1
        st["asked"][st["id"]] = job
        return send({"id": st["id"], "method": "turn/steer", "params": {
            "threadId": st["thread"], "expectedTurnId": st["turn"], "input": user_input(text, (job or {}).get("files"))}})

    def steer(text, job):
        """Give Codex another message while it works. False if it has just finished."""
        with lock:
            if st["done"] or not proc_holder.get("write"):
                return False
            if not st["turn"]:
                st["waiting"].append((text, job))
                return True
            return send_steer(text, job)

    def late(job):
        if job and proc_holder.get("late"):
            proc_holder["late"](job)

    def finish():
        with lock:
            st["done"] = True
            missed = list(st["asked"].values()) + [j for _, j in st["waiting"]]
            st["asked"], st["waiting"] = {}, []
        for job in missed:
            late(job)
        proc_holder["close"]()
        t = threading.Timer(10, lambda: kill_tree(proc_holder["proc"]) if proc_holder.get("proc") else None)
        t.daemon = True
        t.start()

    auto = auto_commands()
    options = {"cwd": project["path"], "sandbox": sandbox_arg(CONFIG["codex_new_args"])}
    if auto:  # the same as `codex exec --approve-for-me`
        options.update(approvalPolicy="on-request", approvalsReviewer="auto_review", sandbox="workspace-write")
    if spec.get("model"):
        options["model"] = spec["model"]

    def on_response(ev):
        n, error = ev["id"], ev.get("error")
        if n in st["asked"]:
            with lock:
                job = st["asked"].pop(n, None)
            if error:  # the turn ended first: handle the message as a new one
                late(job)
            elif progress:
                progress("read the new message")
        elif error:
            st["error"] = error.get("message") or json.dumps(error)
            finish()
        elif n == 0:
            send({"method": "initialized"})
            tid = project["sessions"].get(agent)
            if tid:
                send({"id": 1, "method": "thread/resume", "params": {"threadId": tid, "excludeTurns": True, **options}})
            else:
                send({"id": 1, "method": "thread/start", "params": options})
        elif n == 1:
            st["thread"] = ev["result"]["thread"]["id"]
            params = {"threadId": st["thread"], "input": user_input(prompt, proc_holder.get("files"))}
            if spec.get("effort"):
                params["effort"] = spec["effort"]
            st["started"] = True
            send({"id": 2, "method": "turn/start", "params": params})
        elif n == 2:
            project["sessions"][agent] = st["thread"]
            with lock:
                st["turn"] = ev["result"]["turn"]["id"]
                waiting, st["waiting"] = st["waiting"], []
                for text, job in waiting:
                    send_steer(text, job)

    watch = pulls.Watcher(proc_holder.get("pull") or (lambda url: None))

    def on_event(ev):
        method, params = ev.get("method"), ev.get("params") or {}
        if not method:
            if "id" in ev:
                on_response(ev)
            return
        if "id" in ev:  # Codex asks for approval or input; nobody is there to give it
            if method.endswith("/requestApproval") and "permissions" not in method:
                send({"id": ev["id"], "result": {"decision": "decline"}})
            else:
                send({"id": ev["id"], "error": {"code": -32601, "message": "Not available in Agent Bridge"}})
            return
        mine = params.get("threadId") == st["thread"]
        if method in ("item/started", "item/completed"):
            old = codex_event(method, params)
            item = old["item"]
            if mine:
                watch.event(old)
            if mine and method == "item/completed" and item["type"] == "agent_message":
                st["text"] = item.get("text") or st["text"]
                if item.get("phase") == "commentary":
                    send_notes(proc_holder, item.get("text") or "")
                else:
                    st["final"] = item.get("text") or st["final"]
            what = codex_activity(old)
            if what and progress:
                progress(what)
        elif method == "turn/completed" and mine:
            turn = params.get("turn") or {}
            if turn.get("status") == "failed":
                st["error"] = (turn.get("error") or {}).get("message") or "Codex could not finish."
            finish()

    proc_holder["steer"] = steer
    hello = {"id": 0, "method": "initialize", "params": {
        "clientInfo": {"name": "agent_bridge", "title": "Agent Bridge", "version": VERSION}}}
    code, out, err = run_cli([find_cli("codex"), *CODEX_WEB, *folders.codex_args(project), "app-server"], json.dumps(hello) + "\n", project["path"],
                             proc_holder, on_event, keep_open=True, env=folders.env(project, SETUP.env(account_of(agent))))
    with lock:
        st["done"] = True
    if not st["started"]:
        raise CodexNotStarted(st["error"] or err.strip()[-300:] or f"exit code {code}")
    text = st["final"] or st["text"]
    if st["error"] and not st["final"]:
        raise RuntimeError(f"Codex: {st['error']}")
    if not text and not proc_holder.get("stopped"):
        raise RuntimeError(f"Codex exited with code {code}.\n{err.strip()[-2000:]}")
    return text.strip()


def ask_codex_exec(project, prompt, proc_holder, progress=None, agent="codex"):
    spec = spec_of(agent)
    fd, last_file = tempfile.mkstemp(prefix="bridge-codex-", suffix=".txt")
    os.close(fd)
    try:
        cmd = [find_cli("codex"), *CODEX_WEB, *folders.codex_args(project), "exec", "--json", "--skip-git-repo-check",
               "--output-last-message", last_file]
        if spec.get("model"):
            cmd += ["-m", spec["model"]]
        if spec.get("effort"):
            cmd += ["-c", f"model_reasoning_effort={spec['effort']}"]
        new_args = CONFIG["codex_new_args"]
        if auto_commands():
            # --approve-for-me runs in the workspace-write sandbox itself and can't be combined with --sandbox.
            cmd.append("--approve-for-me")
            new_args = without_flag(new_args, "--sandbox", "-s")
        tid = project["sessions"].get(agent)
        if tid:
            cmd += ["resume", tid, *CONFIG["codex_resume_args"], "-"]
        else:
            cmd += [*new_args, "-"]

        watch = pulls.Watcher(proc_holder.get("pull") or (lambda url: None))

        def on_event(ev):
            watch.event(ev)
            what = codex_activity(ev)
            if what and progress:
                progress(what)

        code, out, err = run_cli(cmd, prompt, project["path"], proc_holder, on_event,
                                 env=folders.env(project, SETUP.env(account_of(agent))))
        last_text = ""
        for line in out.splitlines():
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            new_id = ev.get("thread_id") or ev.get("session_id") or (ev.get("msg") or {}).get("session_id")
            if new_id and not project["sessions"].get(agent):
                project["sessions"][agent] = new_id
            item = ev.get("item") or {}
            if ev.get("type") == "item.completed" and item.get("type") in ("agent_message", "assistant_message"):
                last_text = item.get("text") or last_text
        try:
            file_text = Path(last_file).read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            file_text = ""
        text = file_text or last_text
        if code != 0 and not text:
            raise RuntimeError(f"Codex exited with code {code}.\n{(err or out).strip()[-2000:]}")
        return text.strip()
    finally:
        try:
            os.remove(last_file)
        except OSError:
            pass


def run_command(command, cwd, proc_holder, minutes=10, env=None):
    """Run a command for a plain model and return what it printed."""
    kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {"start_new_session": True}
    proc = subprocess.Popen(command, shell=True, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", env=env, **kwargs)
    proc_holder["proc"] = proc
    if proc_holder.get("stopped"):
        kill_tree(proc)
    try:
        out, end = proc.communicate(timeout=minutes * 60)[0], f"exit code {proc.returncode}"
    except subprocess.TimeoutExpired:
        kill_tree(proc)
        try:
            out = proc.communicate(timeout=10)[0]
        except subprocess.TimeoutExpired:  # something it started still holds the output
            out = ""
        end = f"stopped after {minutes} minutes"
    finally:
        proc_holder["proc"] = None
    return f"{out.strip()}\n({end})".strip()


def chat_file(pid, agent, sid):
    return HOME / "chats" / f"{pid}-{agent}-{sid}.json"


def ask_llm(project, system, message, proc_holder, progress, agent, mode):
    spec = spec_of(agent)
    sid = project["sessions"].get(agent)
    if not sid or not re.fullmatch(r"[0-9a-f]{12}", sid):
        sid = project["sessions"][agent] = uuid.uuid4().hex[:12]
    # Discuss mode is for talking: a plain model gets no tool that could change something.
    access = spec.get("access", "read") if mode in MAKES else "read"
    run = None
    if access == "full" and auto_commands():
        def run(command):
            out = run_command(command, project["path"], proc_holder, env=folders.env(project))
            url = pulls.created(command, out)
            if url and proc_holder.get("pull"):
                proc_holder["pull"](url)
            return out
    return llm.ask(spec, KEYS.get(agent, spec["url"]), project["path"], system, message,
                   chat_file(project["id"], agent, sid), proc_holder, progress or (lambda text: None),
                   write=access in ("edit", "full"), run=run, files=proc_holder.get("files"),
                   timeout=CONFIG["timeout_minutes"] * 60, also=project.get("also_in") or [], closed=[HOME],
                   guides=[s["path"] for s in SKILLS.all()])


def run_agent(agent, project, system, message, proc_holder, progress, mode):
    """Give an agent a message with the rules for it (system) and return its reply."""
    kind = spec_of(agent)["kind"]
    if kind == "llm":
        return ask_llm(project, system, message, proc_holder, progress, agent, mode)
    ask = ask_claude if kind == "claude" else ask_codex
    return ask(project, f"{system}\n\n{message}", proc_holder, progress, agent)


OFFLINE = re.compile(r"ENOTFOUND|EAI_AGAIN|ECONNRESET|ETIMEDOUT|can't reach the api server|connection (failed|reset|error|was lost)|"
                     r"error sending request|stream disconnected|network error|overloaded|"
                     r"(status|error:?|http) ?(code )?(500|502|503|504|529)\b", re.I)
TRY_AGAIN = (15, 60, 180)  # seconds
AGAIN = ("[From Agent Bridge] The connection was lost while you worked on the message below. "
         "Check what is already done, then go on.\n\n")


# ---------------------------------------------------------------- used up limits

# An AI whose limit is used up rests: nobody waits for it, and it comes back by itself. A limit belongs to an account.
RESTING = {}  # {account: {"until": time, "since": time, "who": whose account it was}}
KEPT = set()  # (project id, agent) to tell when the agent is back. The project's file has the work it left: "resting"
WAKE_SECONDS = 10


def resting(agent):
    """When this AI can work again, or 0 if it isn't resting."""
    if agent not in AGENTS or spec_of(agent)["kind"] not in CLIS:
        return 0
    r = RESTING.get(account_of(agent))
    if not r or r["until"] + 30 < time.time():  # a little later, as clocks differ
        return 0
    who = (SETUP.tools.get(account_of(agent)) or {}).get("account")
    return 0 if r["who"] and who and who != r["who"] else r["until"]  # signed in to another account meanwhile


def clock_text(at):
    t, now = time.localtime(at), time.localtime()
    day = "" if t[:3] == now[:3] else time.strftime("%b ", t) + f"{t.tm_mday}, "
    return f"{day}{t.tm_hour % 12 or 12}:{t.tm_min:02} {'PM' if t.tm_hour > 11 else 'AM'}"


def keep_for(pid, agent, job=None):
    """Remember that this project's agent rests, and the job it goes on with after that."""
    left = job and {k: v for k, v in job.items() if k not in ("holder", "shown", "passed", "handed")}

    def fn(p):
        item = p.setdefault("resting", {}).setdefault(agent, {"until": 0, "jobs": []})
        item["until"] = resting(agent)
        if left and not (left.get("step") and any(x.get("step") for x in item["jobs"])):
            item["jobs"].append(left)
    update_project(pid, fn)
    KEPT.add((pid, agent))


def drop_kept(pid, agent=None):
    """The user pressed Stop: what waits for a resting AI doesn't start any more."""
    def fn(p):
        for a, item in (p.get("resting") or {}).items():
            if agent in (None, a):
                item["jobs"] = []
    if any(x["jobs"] for x in ((read_project(pid) or {}).get("resting") or {}).values()):
        update_project(pid, fn)


def wake_rested():
    """Bring back the AIs that can work again."""
    for pid, agent in list(KEPT):
        if resting(agent):
            continue
        KEPT.discard((pid, agent))
        found = []
        update_project(pid, lambda p: found.append((p.get("resting") or {}).pop(agent, None)))
        if found and found[0] and agent in team_of(read_project(pid) or {}):
            worker_for(pid).back(agent, found[0]["jobs"])


def watch_resting():
    """Who was resting when the app was closed still is, or comes back now."""
    for x in list_projects():
        for agent, item in ((read_project(x["id"]) or {}).get("resting") or {}).items():
            KEPT.add((x["id"], agent))
            if agent in AGENTS:
                old = RESTING.get(account_of(agent)) or {"until": 0}
                RESTING[account_of(agent)] = {"until": max(old["until"], item["until"]), "since": 0, "who": ""}

    def loop():
        while True:
            try:
                wake_rested()
            except Exception as e:  # the next look may work
                print(f"Couldn't bring back a resting AI: {e}")
            time.sleep(WAKE_SECONDS)
    threading.Thread(target=loop, daemon=True).start()


# ---------------------------------------------------------------- relay worker

class Lane:
    """One agent's work in one project. Each agent has its own lane, so both can work at the same time."""

    def __init__(self, worker, agent):
        self.worker, self.pid, self.agent = worker, worker.pid, agent
        self.jobs = queue.Queue()
        self.lock = threading.Lock()
        self.job = None        # what the agent works on now
        self.started = None    # when it started
        self.activity = []     # recent steps: [{"t": time, "text": ...}]
        self.background = {"background": [], "waits": False}  # its long jobs, and whether it only waits for them
        threading.Thread(target=self.loop, daemon=True).start()

    @property
    def busy(self):
        return self.job is not None or not self.jobs.empty()

    def deliver(self, job):
        """Add the job to what the agent is doing now if it can take it ("live"), else queue it."""
        with self.lock:
            cur = self.job
            steer = cur and not cur["holder"].get("stopped") and cur["holder"].get("steer")
            if steer:
                text = f"[From {self.sender(job)}, while you are working]\n{job['text']}{attach.describe(job['files'])}{self.skills_for(job)}\n\n{LIVE_NOTE}"
                if job["how"] == "decide":
                    text += "\n" + LIVE_TEAM
                if job["mode"] != cur["mode"]:
                    text = self.rules(job["mode"]) + "\n\n" + text
                if steer(text, job):
                    # A word to one agent doesn't end the teamwork it is in.
                    cur.update({k: job[k] for k in ("mode", "confirming") + (() if job["how"] == "only" else ("relay",))})
                    return "live"
            self.put(job)
            return "queued" if cur else "started"

    def put(self, job):
        self.worker.begin()
        self.jobs.put(job)

    def stop(self):
        with self.lock:
            while not self.jobs.empty():
                try:
                    self.jobs.get_nowait()
                except queue.Empty:
                    break
                self.worker.end()
            job = self.job
            if job:
                job["holder"]["stopped"] = True
        if job:
            if job["holder"].get("cancel"):
                job["holder"]["cancel"]()
            if job["holder"].get("proc"):
                kill_tree(job["holder"]["proc"])

    def loop(self):
        while True:
            job = self.jobs.get()
            with self.lock:
                self.started, self.activity = time.time(), []
                self.show_background([], False)
                job["holder"]["background"] = self.show_background
                self.job = job
            try:
                self.handle(job)
            except Exception as e:  # never let the lane die
                self.worker.ends.append(None)
                if job["holder"].get("stopped"):
                    self.say("user", f"{name_of(self.agent)} stopped.", "info", sender="bridge")
                else:
                    kind = spec_of(self.agent)["kind"]
                    if kind in CLIS and self.rest(job, str(e)):
                        continue
                    self.worker.out.add(self.agent)
                    help_ = SETUP.refused(account_of(self.agent), str(e)) if kind in CLIS else ""
                    heir = self.heir(job)
                    self.say("user", f"Error: {e}{help_}", "error", sender="bridge")
                    if heir:
                        self.say("user", f"{name_of(heir)} takes over from {name_of(self.agent)}.", "info", sender="bridge")
                        self.worker.lane(heir).deliver(self.take_over(job))
            finally:
                self.worker.end()  # before the page sees that the work is over
                with self.lock:
                    self.job = None

    def take_over(self, job):
        """This agent's job, for the teammate that finishes it."""
        task = job.get("task") or job["text"]
        return {**new_job("bridge", TAKE_OVER.format(who=name_of(self.agent), text=task), True, job["mode"],
                          confirming=job["confirming"], group=job["group"], files=job["files"]), "task": task}

    def rest(self, job, error):
        """If the agent failed because its limit is used up, say until when, and see that its work goes on. Else False."""
        self.progress("checking its limits")
        found = SETUP.used_up(account_of(self.agent), error)
        if not found:
            return False
        if job["holder"].get("stopped"):
            self.say("user", f"{name_of(self.agent)} stopped.", "info", sender="bridge")
            return True
        limit, until = found
        account = account_of(self.agent)
        RESTING[account] = {"until": until, "since": time.time(), "who": (SETUP.tools.get(account) or {}).get("account")}
        me = name_of(self.agent)
        said = f"{me} is resting until {clock_text(until)}. Its usage limit{f' ({limit})' if limit else ''} is used up."
        heir = self.heir(job, limit=True)
        if heir:
            keep_for(self.pid, self.agent)
            self.say("user", f"{said} {name_of(heir)} takes over until then.", "info", sender="bridge")
            self.worker.lane(heir).deliver(self.take_over(job))
            return True
        # Nobody else can: the work waits for whoever is back first.
        who, left = self.agent, {**job, "task": job.get("task") or job["text"]}
        if job["relay"] and job["how"] != "only" and not job.get("step"):
            team = [a for a in team_of(read_project(self.pid) or {}) if not job["group"] or a in job["group"]]
            who = min([self.agent] + [a for a in team if self.may_replace(a) and resting(a)], key=resting)
        if who != self.agent:
            keep_for(self.pid, self.agent)
            left = self.take_over(job)
        keep_for(self.pid, who, left)
        then = "It goes on by itself then." if who == self.agent else f"{name_of(who)} goes on by itself at {clock_text(resting(who))}."
        self.say("user", f"{said} {then}", "info", sender="bridge")
        return True

    def may_replace(self, other):
        """The app never moves work to another account of the same kind to get around a limit."""
        return spec_of(other)["kind"] != spec_of(self.agent)["kind"]

    def took(self, text):
        """Take the messages the agent says it dealt with ([TOOK n]) out of the queue."""
        done = {int(n) for n in TOOK.findall(text)}
        if done:
            self.worker.unqueue(done)
        return TOOK.sub("", text) if done else text

    def tell(self, item):
        """Let the agent at work read a message that is in the queue. "live" if it could."""
        with self.lock:
            cur = self.job
            steer = cur and not cur["holder"].get("stopped") and cur["holder"].get("steer")
            files = FILES.for_ai(self.pid, item["files"])
            job = {**new_job("user", item["text"], item["relay"], item["mode"], files=files), "queued": True}
            text = f"[From the user, while you are working]\n{item['text']}{attach.describe(files)}{self.skills_for(job)}\n\n{QUEUED.format(n=item['n'])}"
            if item["to"] == "team":
                text += "\n" + LIVE_TEAM
            return "live" if steer and steer(text, job) else "queued"

    def skills_for(self, job):
        """What to add if the user names a skill with /name."""
        return SKILLS.asked(job["text"], spec_of(self.agent).get("service") not in LOCAL) if job["sender"] in ("user", "bridge") else ""

    def heir(self, job, limit=False):
        """Who finishes this agent's work when it fails, so the user doesn't have to restart the team. None if nobody can."""
        if job.get("step") or not job["relay"] or job["how"] == "only":
            return None
        return next((a for a in self.others(group=job["group"]) if not limit or self.may_replace(a)), None)

    def say(self, to, text, kind="message", sender=None, live=False, changed=None, made=None):
        return add_message(self.pid, sender or self.agent, to, text, kind=kind, live=live, changed=changed, made=made)

    @staticmethod
    def sender(job):
        return {"user": "the user", "bridge": "Agent Bridge"}.get(job["sender"]) or name_of(job["sender"])

    def others(self, p=None, group=None):
        """The teammates that can work (only those in group, if given), starting with the one whose turn is next."""
        team = [a for a in team_of(p or read_project(self.pid) or {}) if not group or a in group]
        i = team.index(self.agent) + 1 if self.agent in team else 0
        return [a for a in team[i:] + team[:i] if a != self.agent and a not in self.worker.out and not resting(a)]

    def rules(self, mode, others=None):
        others = self.others() if others is None else others
        pull = QUALITY_RULE + PULL_RULE if mode in ("build", "auto") else ""
        if mode in MAKES:
            painters = [AGENTS[a] for a in others if spec_of(a)["kind"] == "codex"]
            pull += MADE_RULE.replace("{painter}", (
                " You can create pictures from a description with your image generation tool."
                if spec_of(self.agent)["kind"] == "codex" else
                f" {painters[0]} can create pictures from a description: ask for that instead of drawing one with code."
                if painters else ""))
        if not others:
            return (SOLO_RULES[mode] + SOLO_ASK + pull).format(ask=ASK_MARK, me=AGENTS[self.agent])
        other = AGENTS[others[0]] if len(others) == 1 else "your teammates"
        return (MODE_RULES[mode] + pull).format(other=other, done=DONE_MARK, ask=ASK_MARK, me=AGENTS[self.agent])

    def progress(self, text):
        if self.activity and self.activity[-1]["text"] == text:
            return
        self.activity = (self.activity + [{"t": time.time(), "text": text}])[-8:]

    def show_background(self, jobs, waits):
        self.background = {"background": jobs, "waits": bool(jobs) and waits}

    def handle(self, job):
        agent = self.agent
        p = read_project(self.pid)
        if p is None or agent not in AGENTS:
            return
        if job.get("step"):
            return self.worker.steps.handle(self, job)
        only = job["how"] == "only"
        others = self.others(p, None if only else job["group"])
        names = [AGENTS[a] for a in others]
        relay = job["relay"] and bool(others) and not only
        first = not p["sessions"].get(agent)
        plain = spec_of(agent)["kind"] == "llm"
        local = spec_of(agent).get("service") in LOCAL  # mostly small models: one simple thing at a time
        many = len(others) > 1
        name = "your teammates" if many else names[0] if names else "the next AI"
        mark = f"[TO NAME] (NAME is {' or '.join(n.upper() for n in names)})" if many else note_mark(name)
        team_rule = TEAM_RULE.format(me=AGENTS[agent], next=names[0], roster="; ".join(
            f"{AGENTS[a]} ({abilities(a)})" for a in others)) if others else ""
        parts = [self.rules(job["mode"], others), LIVE_RULE.format(other=name, mark=mark) if others else SOLO_LIVE, LATEST_RULE]
        where = folders.rule(p)
        if relay and not local:
            parts.append(NOTE_RULE.format(other="that teammate" if many else name, mark=mark))
        if others and (many or plain or spec_of(others[0])["kind"] == "llm"):
            parts.append(team_rule)
        if only and others:
            parts.append(ONLY_YOU)
        elif relay and job["how"] == "together":
            lead = next(a for a in team_of(p) if a == agent or a in others)
            parts.append(TOGETHER.format(other=name, mark=mark, lead=AGENTS[lead]))
        elif relay and job["how"] == "decide":
            parts.append(DECIDE.format(mark=mark) + (FIND_RULE if job["mode"] == "auto" and not local else ""))
        if spec_of(agent)["kind"] == "claude":
            parts.append(KEEP_RULE)
        if not local:  # a small model does better with fewer rules
            parts.append(SKILLS.rule())
        parts.append(REPLY_RULE.format(other="NAME (the teammate)" if many else name))
        system = where + " ".join(parts)
        if plain:  # it gets its instructions anew each time
            team_parts = [team_rule] + parts[3:-1] if others else [] if local else parts[-2:-1]
            system = PLAIN_RULES.format(
                me=AGENTS[agent], project=p["name"], work=PLAIN_WORK[job["mode"]], ask=ASK_MARK,
                diagram="" if local else PLAIN_DIAGRAM,
                check="Never ask the user to test or confirm your work: ask a teammate. " if others else "",
                team=" ".join(dict.fromkeys(team_parts)), done=PLAIN_DONE[job["mode"]].format(done=DONE_MARK) if others else "") + "\n" + where
        elif first:
            system = (PREAMBLE if others else SOLO_PREAMBLE).format(me=AGENTS[agent], other=" and ".join(names), project=p["name"],
                                     others_are="other AI agents" if many else "another AI coding agent",
                                     path=p["path"], done=DONE_MARK) + "\n" + system
        seen = len(p["messages"])
        missed, older = self.missed(p, job) if others else ("", [])
        message = f"{missed}[From {self.sender(job)}]\n{job['text']}{attach.describe(job['files'])}{self.skills_for(job)}"

        def notes(text):
            """Pass notes in the agent's running commentary to the teammates at once."""
            text = self.took(text)
            for to, note in [] if local else split_notes(text, names):
                job["handed"] = True
                if relay and not job["holder"].get("stopped") and self.worker.take_hop():
                    self.pass_on(job, others[names.index(to)], note, kind="note")

        def interim(text):
            text = self.took(text or "").strip()
            if text:
                told = text
                for mark in (DONE_MARK, ANSWER_MARK, WAIT_MARK, KEEP_MARK):
                    told = told.replace(mark, "")
                named = [] if local or not relay else dict.fromkeys(n for n, _ in split_notes(told, names))
                to = [a for a in (others[names.index(n)] for n in named) if self.worker.take_hop()]
                if to and not job["holder"].get("stopped"):  # the teammate must not wait for a job that may never end
                    job.update(handed=True, passed=text)
                    self.pass_on(job, to if len(to) > 1 else to[0], told.strip())
                    return
                job["shown"] = text, self.say("user", told.strip(), made=self.worker.made(self, text))

        job["holder"].update(mode=job["mode"], files=older + job["files"], notes=notes, interim=interim, late=lambda j: None if j.get("queued") else self.put(j),
                             pull=lambda url: note_pull(self.pid, url, agent))
        nudge = None
        if relay and job["how"] == "decide" and job["mode"] in MAKES and not local:
            nudge = threading.Timer(HAND_OVER_AFTER, self.hand_over, (job, others, HAND_OVER.format(other=name, mark=mark)))
            nudge.daemon = True
            nudge.start()
        try:
            reply = self.took(self.ask(p, system, message, job)).replace(KEEP_MARK, "").strip()
            if job["holder"].get("left"):
                self.say("user", STILL_RUNS.format(what=", ".join(job["holder"]["left"]), who=name_of(agent)), "info", sender="bridge")
            update_project(self.pid, lambda q: q.setdefault("seen", {}).update({agent: seen}))
        finally:
            if nudge:
                nudge.cancel()
            sid = p["sessions"].get(agent)
            if sid:  # only this agent's: the other one may have saved its own meanwhile
                update_project(self.pid, lambda q: q["sessions"].update({agent: sid}))
        if job["holder"].get("stopped"):
            self.worker.ends.append(None)
            self.say("user", f"{name_of(agent)} stopped.", "info", sender="bridge")
            return
        back = [] if others or not job["relay"] or only else self.others(group=job["group"])
        if back:  # it began alone, as the others were resting. One is back, so it can check the result.
            others, names, relay = back, [AGENTS[a] for a in back], True
        if reply and reply == job.get("passed"):  # its teammate has this reply already
            return
        if self.move(job, reply):
            return
        changed = job["holder"].get("changed") if plain and abilities(agent) != ACCESS["read"] and job["mode"] in MAKES else None
        facts = None if changed is None else FACTS.format(
            who=AGENTS.get(agent, "It"), what="changed " + ", ".join(changed[:20]) if changed else "changed no files with its tools")
        if job["mode"] == "auto" and self.find_ideas(p, job, reply, relay, others):
            return
        quick = reply.rstrip().endswith(ANSWER_MARK)
        reply = reply.replace(ANSWER_MARK, "").strip() + (f"\n{DONE_MARK}" if quick else "")
        waits = reply.rstrip().endswith(WAIT_MARK)
        reply = reply.replace(WAIT_MARK, "").strip() if waits else reply
        busy = [a for a in others if self.worker.lane(a).busy] if waits and relay else []
        if busy:
            # The teammate at work sends its result here when it is done. Only real news goes to it, as a note.
            told = [others[names.index(n)] for n in dict.fromkeys(n for n, _ in split_notes(reply, names))]
            to = [a for a in told or (busy[:1] if len(reply) > 200 else []) if self.worker.take_hop()]
            if to:
                self.pass_on(job, to if len(to) > 1 else to[0], reply, kind="note", changed=changed)
                return
            self.say("user", reply or f"{name_of(agent)} waits for {name}.")
            return
        question, reply = split_ask(reply)
        if question and relay and local and self.worker.take_hop():
            # Small models ask a lot. A teammate answers, or asks the user if it is really the user's choice.
            self.pass_on(job, others[0], f"{reply}\n\n{facts or ''}\n{ANSWER_IT.format(ask=ASK_MARK)}",
                         shown=reply, changed=changed)
            return
        done = question is None and (reply.rstrip().endswith(DONE_MARK) or bool(back))
        if question:
            self.worker.ends.append("question")
            self.say("user", reply, "question", changed=changed, made=self.worker.made(self, reply))
            self.say("user", f"{name_of(agent)} is waiting for your answer. Reply below to continue.",
                     "info", sender="bridge")
            return
        # In Build and Research mode one agent's [DONE] is checked by another before the relay stops.
        confirm = relay and done and not quick and job["mode"] in MAKES and not job.get("confirming")
        named = [others[names.index(n)] for n in dict.fromkeys(n for n, _ in split_notes(reply, names))]
        # It still asks a teammate for something: that counts more than its closing mark. Only once, so that it ends.
        join = relay and done and not confirm and bool(named) and not job.get("confirming")
        wants_relay = relay and (not done or confirm or join)
        if wants_relay and self.worker.take_hop():
            to = named or others[:1]
            if join:
                reply = reply.rstrip().removesuffix(DONE_MARK).rstrip()
            text = reply + ("\n\n" + JOIN_IN.format(who=AGENTS[agent], done=DONE_MARK) if join else "")
            if confirm:
                # The best placed teammate checks: one that can run the tests, else one that can see the files.
                to = [max(others, key=lambda a: list(ACCESS.values()).index(abilities(a)))]
                check = {"auto": CONFIRM_AUTO, "build": CONFIRM_DONE}.get(job["mode"], CONFIRM_RESEARCH)
                text = reply + "\n\n" + check.format(who=AGENTS[agent], done=DONE_MARK)
            if facts:
                text += "\n\n" + facts
            to = to[:1] + [a for a in to[1:] if self.worker.take_hop()]
            self.pass_on(job, to if len(to) > 1 else to[0], text, shown=reply or "(empty reply)",
                         confirming=confirm or join and len(to) == 1, changed=changed)
            return
        shown, answer = job.get("shown") or (None, None)
        if not reply or shown != reply:  # else the user has it already
            answer = self.say("user", reply or "(empty reply)", changed=changed, made=self.worker.made(self, reply))
        self.worker.ends.append(answer)
        if wants_relay and not done:
            self.worker.ends.append(None)
            if self.worker.closes(others):
                # Always end with a result, instead of asking the user to write "continue".
                self.say("user", f"The team reached its limit of messages. {name_of(agent)} writes the final report.",
                         "info", sender="bridge")
                self.put(new_job("bridge", CLOSING, False, job["mode"], group=job["group"]))

    def move(self, job, reply):
        """The user wants the work, or installs, in another folder: change to it and go on. True if this reply is dealt with."""
        found, said = folders.marks(reply)
        if not found or job.get("moves", 0) >= 3:
            return False
        if said.strip():
            self.say("user", said.replace(DONE_MARK, "").replace(ANSWER_MARK, "").replace(WAIT_MARK, "").strip() or "(empty reply)")
        text = job.get("told") or job["text"]
        try:
            what = change_folders(self.pid, found, self)
            note = folders.MOVED.format(what=what, text=text)
        except ValueError as e:
            note = folders.REFUSED.format(why=e, ask=ASK_MARK, text=text)
        again = {**new_job(job["sender"], note, job["relay"], job["mode"], confirming=job["confirming"], how=job["how"],
                           group=job["group"], files=job["files"]), "told": text, "moves": job.get("moves", 0) + 1}
        self.put(again)
        return True

    def find_ideas(self, p, job, reply, relay, others):
        """The team wants the search in steps: start it. True if this reply is dealt with."""
        said, mark, wish = reply.partition(FIND_MARK)
        if not mark:
            return False
        said = said.strip()
        if said:
            self.say("user", said)
        asked = next((m for m in reversed(p["messages"]) if m["from"] == "user"), {"text": job["text"]})
        text = asked["text"] + (f"\n\n[What {name_of(self.agent)} knows about it from the chat]\n{wish.strip()}" if wish.strip() else "")
        try:
            if not relay or job.get("searched"):
                raise ValueError("it needs a team that works together")
            self.worker.steps.start(text, asked.get("files"), [a for a in team_of(p) if a == self.agent or a in others], lane=self)
        except (ValueError, OSError) as e:
            again = new_job("bridge", f"The idea search can't start now: {e} Do the research yourselves in the normal way.\n\n{job['text']}",
                            job["relay"], "auto", how=job["how"], group=job["group"])
            again["searched"] = True
            self.put(again)
        return True

    def ask(self, project, system, message, job):
        """Run the agent. If only the connection fails, try again a few times instead of leaving the work undone."""
        for seconds in (*TRY_AGAIN, None):
            try:
                reply = run_agent(self.agent, project, system, message, job["holder"], self.progress, job["mode"])
                rest = resting(self.agent) and RESTING.get(account_of(self.agent))
                if rest and self.started > rest["since"] and not job["holder"].get("stopped"):
                    rest["until"] = 0  # it works again, for example after more credits were bought
                return reply
            except Exception as e:
                if seconds is None or job["holder"].get("stopped") or not OFFLINE.search(str(e)):
                    raise
            self.say("user", f"{name_of(self.agent)} lost the connection. Trying again in {seconds} seconds.", "info", sender="bridge")
            self.progress("waiting for the connection")
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                if job["holder"].get("stopped"):
                    raise RuntimeError("Stopped.")
                time.sleep(0.2)
            if not message.startswith(AGAIN):
                message = AGAIN + message

    def hand_over(self, job, others, text):
        """It works alone on a message for the whole team: remind it once to share the work."""
        with self.lock:
            steer = job["holder"].get("steer")
            if (self.job is job and steer and not job.get("handed") and not job["holder"].get("stopped")
                    and not any(self.worker.lane(a).busy for a in others)):
                steer(text, None)

    def missed(self, p, job, limit=9000):
        """What the team and the user said since this agent's last turn, that wasn't sent to it, and the files with it."""
        agent, messages = self.agent, p["messages"]
        new = agent not in (p.get("seen") or {}) and not p["sessions"].get(agent)  # it may have joined later
        since = (p.get("seen") or {}).get(agent, len(messages) if p["sessions"].get(agent) else 0)
        out, files, users = [], [], 24000  # the user's own words count most: a teammate retelling them loses half
        small = spec_of(agent).get("service") in LOCAL
        waiting = {x["n"] for x in p.get("queue") or []}
        for m in reversed(messages[since:]):
            step = m.get("step")  # of a search in steps, only the request and the answer; this session wasn't part of it
            if step and step not in ("request", "final"):
                continue
            if not step and (m["from"] in ("bridge", agent) or m["to"] == agent or m.get("first") == agent or m["kind"] == "error"
                    or isinstance(m["to"], list) and agent in m["to"]):
                continue
            if not step and m["to"] in ("all", "both") and (not new or m["text"] == job["text"]):
                continue
            text = m["text"].replace(DONE_MARK, "").strip()
            user = m["from"] == "user" and not small
            if (users if user else limit) < 0:
                continue
            most = max(3000, users) if user else 3000
            text = text if len(text) <= most else text[:most] + " ... (shortened)"
            text += FREE.format(n=m["n"]) if m["n"] in waiting else ""
            sent = FILES.for_ai(self.pid, m.get("files"))
            files = sent + files
            out.append(f"{name_of(m['from'])} to {name_of(m['to'])}: {text}{attach.describe(sent)}")
            if user:
                users -= len(text)
            else:
                limit -= len(text)
        return MISSED.format(text="\n\n".join(reversed(out))) if out else "", files

    def pass_on(self, job, to, text, shown=None, kind="message", confirming=False, changed=None):
        """Send text to another agent, or a list of them: into its current work if it is busy, else as a new job."""
        lanes = [self.worker.lane(a) for a in (to if isinstance(to, list) else [to])]
        shown = shown or text
        if self.worker.check_in():
            text += "\n\n" + CHECK_IN.format(done=DONE_MARK)
        self.say(to, shown, kind, live=any(x.job is not None for x in lanes), changed=changed)
        for lane in lanes:
            lane.deliver(new_job(self.agent, text, job["relay"], job["mode"], confirming=confirming, group=job["group"]))


def change_folders(pid, found, lane=None):
    """Change where the team works: found is [(kind, folder)], see folders.marks(). Returns a sentence that says what changed.
    lane: the AI that asks for it; then the user must have named the folder. ValueError says why it can't be done."""
    p = read_project(pid)
    said = [m["text"] for m in p["messages"] if m["from"] == "user"]
    new = {"path": p["path"], "also_in": list(p.get("also_in") or []), "installs": p.get("installs") or ""}
    paths = []
    for kind, text in found:  # check all of them before anything is made
        path = folders.full(text, [HOME.resolve()])
        same_drive = kind == "install" and folders.WIN and path.drive.lower() == Path(p["path"]).drive.lower()
        if lane and not same_drive and not folders.allowed(path, said, [p["path"], *new["also_in"], new["installs"]]):
            raise ValueError(f"The user hasn't named {path} or its drive.")
        paths.append((kind, path))
    for kind, path in paths:
        path = folders.make(path)
        if kind == "work":
            new.update(path=path, also_in=[])
        elif kind == "install":
            new["installs"] = path
    new["also_in"] = list(dict.fromkeys(new["also_in"] + [str(x) for k, x in paths if k == "also work"]))
    return set_folders(pid, new, lane)


def set_folders(pid, new, lane=None):
    """Save the folders, and tell the user and the AIs at work."""
    old = read_project(pid)

    def save(p):
        for m in p["messages"]:  # files that were shown stay where they are
            for f in m.get("made") or []:
                f.setdefault("root", p["path"])
        p.update(new)
    update_project(pid, save)
    what = []
    if os.path.normcase(new["path"]) != os.path.normcase(old["path"]):
        what.append(f"The team now works in {new['path']}.")
    more = [x for x in new["also_in"] if x not in (old.get("also_in") or [])]
    if more:
        what.append(f"The team can now also change files in {' and '.join(more)}.")
    if new["installs"] and new["installs"] != old.get("installs"):
        what.append(f"Installs, downloads and temporary files now go in {new['installs']}.")
    if not new["installs"] and old.get("installs"):
        what.append("Installs go to their normal places again.")
    if [x for x in old.get("also_in") or [] if x not in new["also_in"]] and not what:
        what.append(f"The team now works only in {new['path']}.")
    if not what:
        return f"You already work in {new['path']}."
    what = " ".join(what)
    add_message(pid, "bridge", "user", what, kind="info")
    others = [x for x in list(worker_for(pid).lanes.values()) if x is not lane]
    for x in others:
        with x.lock:
            steer = x.job and not x.job.get("step") and not x.job["holder"].get("stopped") and x.job["holder"].get("steer")
            if steer:
                steer(folders.TEAM_MOVED.format(what=what), None)
    if old.get("made_folder") and new["path"] != old["path"] and not any(x.busy for x in others):
        try:
            os.rmdir(old["path"])  # made for this project and never used; it only goes if it is empty
        except OSError:
            pass
    return what


def name_of(who):
    """The name of an agent (also of one that was removed), or of several."""
    if isinstance(who, list):
        return " and ".join(name_of(a) for a in who)
    if who in ("user", "all", "both", "team"):
        return "the user" if who == "user" else "everyone"
    return AGENTS.get(who) or (CONFIG["ais"].get(who) or {}).get("name", who)


def new_job(sender, text, relay, mode, confirming=False, how=None, group=None, files=None):
    """how: "decide" (the team decides who does what), "together" (all start at once), "only" (just this agent) or None.
    group: the agents that take part; None is the whole team."""
    return {"sender": sender, "text": text, "relay": relay, "mode": mode if mode in MODES else "build",
            "confirming": confirming, "how": how, "group": group, "files": files or [], "holder": {"proc": None}}


HAND_OVER_AFTER = 90  # seconds
# Without a limit from the user, the team checks after this many messages what is missing, and goes on by itself.
ROUND = {"auto": 30, "build": 30, "research": 14, "discuss": 6}
ROUNDS = 5  # more rounds after the first; the end of it only guards against AIs that never finish


class ProjectWorker:
    def __init__(self, pid):
        self.pid = pid
        self.steps = research.Steps(self, sys.modules[__name__])
        self.hops = 0  # relays and notes left; shared, so two agents can't multiply them
        self.size = self.rounds = 0  # messages in a round, and rounds left
        self.checking = self.closed = False
        self.turn = threading.Lock()  # one next step at a time
        self.out = set()  # who failed since the user's last message, so nobody waits for it
        self.lock = threading.Lock()
        self.lanes = {}
        self.open = 0   # jobs waiting or being worked on
        self.since = time.time()  # when the team started on what it does now
        self.shown = {}  # files the AIs made that a message already shows: {path: time}
        self.ends = []  # how jobs ended since the team started: an answer to the user, "question", or None (cut short)

    def begin(self):
        with self.lock:
            if not self.open:
                self.ends = []
                self.since = time.time() - 1  # some disks keep rounded times
            self.open += 1

    def end(self):
        self.end_job()
        if not self.open and not (self.ends and self.ends[-1] is None):  # not after Stop or an error nobody could solve
            self.next()

    def unqueue(self, done):
        update_project(self.pid, lambda p: p.update({"queue": [x for x in p.get("queue") or [] if x["n"] not in done]}))

    def back(self, agent, jobs):
        """A resting agent can work again: go on with what it left."""
        self.out.discard(agent)
        add_message(self.pid, "bridge", "user", f"{name_of(agent)} is back{' and goes on with its work' if jobs else ''}.", kind="info")
        for job in jobs:
            if job.get("step"):
                try:
                    self.steps.resume()
                except (ValueError, OSError):
                    pass  # it is finished, or going on already
                continue
            if not self.size:  # the app was closed meanwhile
                self.budget(None, job["mode"])
            self.lane(agent).put({**job, "text": RESTED + job["text"].removeprefix(RESTED), "holder": {"proc": None}})

    def next(self):
        """Nobody is working: start with the oldest message that waits in the queue. False if there is none."""
        with self.turn:
            queue_ = (read_project(self.pid) or {}).get("queue") or []
            if self.open or not queue_:
                return False
            item = queue_[0]
            self.unqueue({item["n"]})
            team = team_of(read_project(self.pid))
            to = item["to"]
            to = [a for a in to if a in team] if isinstance(to, list) else to if to in (*team, "all", "team") else "team"
            short = " ".join(item["text"].split()) or "your files"
            add_message(self.pid, "bridge", "user", f"Next step: {short[:100]}{'...' if len(short) > 100 else ''}", kind="info")
            self.submit(to or "team", "user", f"{item['text']}\n\n{NEXT}", item["relay"], item["limit"], item["mode"],
                        item["files"], fresh=True)
            return True

    def end_job(self):
        """A job is over. After the last one, mark which message is the final answer, so the user doesn't have to guess."""
        with self.lock:
            self.open -= 1
            if self.open or "question" in self.ends:
                return
            answers = []
            while self.ends and self.ends[-1]:
                answers.append(self.ends.pop())
            done = [m for m in answers if m["text"].rstrip().endswith(DONE_MARK)]
            final = {m["n"] for m in done[:1] or answers}  # several AIs can each answer on their own

            def mark(p):
                for m in p["messages"]:
                    if m["n"] in final:
                        m["final"] = True
            if final:
                update_project(self.pid, mark)

    def made(self, lane, reply):
        """The files the team made for the user and hasn't shown yet: see made.find()."""
        alone = not any(x.busy for x in list(self.lanes.values()) if x is not lane)
        try:
            p = read_project(self.pid)
            return made.find_all([p["path"], *(p.get("also_in") or [])], self.since, self.shown, reply, alone)
        except (OSError, TypeError):  # the folder or the project is gone
            return None

    def lane(self, agent):
        with self.lock:
            if agent not in self.lanes:
                self.lanes[agent] = Lane(self, agent)
            return self.lanes[agent]

    def take_hop(self):
        with self.lock:
            if self.hops <= 0:
                if self.rounds <= 0:
                    return False
                self.rounds -= 1
                self.hops, self.checking = self.size, True
            self.hops -= 1
            return True

    def budget(self, limit, mode):
        """How many messages the AIs may exchange. limit None: as many as the work needs."""
        with self.lock:
            self.size = ROUND[mode]
            self.hops, self.rounds = (self.size, ROUNDS) if limit is None else (limit, 0)
            self.checking = False
            self.closed = limit == 0  # no relay wanted, so there is nothing to sum up either
            self.out.clear()

    def check_in(self):
        with self.lock:
            now, self.checking = self.checking, False
            return now

    def closes(self, others):
        """True once, for the last agent at work when the messages are used up: it writes the final report."""
        if any(self.lane(a).busy for a in others):
            return False
        with self.lock:
            now, self.closed = not self.closed, True
            return now

    def first(self, team):
        """Who reads a message to the whole team first: one that is working, else the first that isn't a small local model."""
        return next((a for a in team if self.lane(a).job is not None and not resting(a)), self.able(team))

    @staticmethod
    def able(team):
        awake = [a for a in team if not resting(a)] or sorted(team, key=resting)
        return ([a for a in awake if spec_of(a).get("service") not in LOCAL] + awake)[0]

    def submit(self, target, sender, text, relay, max_hops, mode, files=None, fresh=False):
        """Send a message. target: "team" (they decide who does what), "all" (everyone starts at once),
        a list (only these agents take part) or one agent (it starts, the relay goes on with the team).
        fresh: always as a new job, never into one that is just ending.
        Returns how each agent got it."""
        self.budget(max_hops, mode)
        team = team_of(read_project(self.pid) or {})
        group = how = None
        if target == "team":
            targets, how = [self.able(team) if fresh else self.first(team)], "decide"
        elif target in ("all", "both"):
            targets, how = [a for a in team if not resting(a)] or [self.able(team)], "together"
        elif isinstance(target, list):
            targets, group, how = target, target, "together" if len(target) > 1 else "only"
        else:
            targets = [target]
        jobs = {a: new_job(sender, text, relay, mode, how=how, group=group, files=FILES.for_ai(self.pid, files)) for a in targets}
        return {a: self.lane(a).put(job) if fresh else self.lane(a).deliver(job) for a, job in jobs.items()}

    def stop(self, agent=None):
        if agent is None or agent in self.lanes and self.lanes[agent].job is not None:
            self.steps.pause()  # first, so that no next step starts
        for a, lane in list(self.lanes.items()):
            if agent in (None, a):
                lane.stop()

    def working(self):
        return [{"agent": a, "started": lane.started, "now": time.time(), "activity": lane.activity, **lane.background}
                for a, lane in list(self.lanes.items()) if lane.job is not None]

    @property
    def status(self):
        names = [name_of(a) for a, lane in list(self.lanes.items()) if lane.busy]
        return f"{', '.join(names[:-1])}{' and ' if names[1:] else ''}{names[-1]} {'are' if len(names) > 1 else 'is'} working..." if names else "idle"


WORKERS = {}
WORKERS_LOCK = threading.Lock()


def worker_for(pid):
    with WORKERS_LOCK:
        if pid not in WORKERS:
            WORKERS[pid] = ProjectWorker(pid)
        return WORKERS[pid]


# ---------------------------------------------------------------- web server

LOOPBACK = ("127.0.0.1", "localhost", "::1")


CONFIG_LOCK = threading.RLock()


def public_ais():
    """Every AI for the page: the built-in ones, yours, and removed ones (their messages still need a name)."""
    out = [{"id": k, "name": v, "kind": k, "builtin": True} for k, v in CLIS.items()]
    for k, a in CONFIG["ais"].items():
        out.append({**{x: a.get(x) for x in ("name", "kind", "service", "url", "model", "effort", "access", "context",
                                             "removed", "own_account")},
                    "id": k, "has_key": a["kind"] == "llm" and bool(KEYS.get(k, a["url"]))})
    return out


def change_ais(data):
    """Add, change or remove an AI, or list the models of a service. ValueError says what is wrong."""
    action, aid = data.get("action"), str(data.get("id") or "")
    old = CONFIG["ais"].get(aid)
    if aid and (not old or old.get("removed")):
        raise ValueError("That AI doesn't exist.")
    if action == "remove" and aid:
        if any(aid in w.lanes and w.lanes[aid].busy for w in list(WORKERS.values())):
            raise ValueError(f"{old['name']} is working. Stop it first.")
        if old.get("own_account"):
            SETUP.forget(aid)
        with CONFIG_LOCK:
            save_config({"ais": {**CONFIG["ais"], aid: {**old, "removed": True}}})
            load_agents()
        KEYS.put(aid, "", "")
        return {"ok": True}
    if action not in ("save", "models"):
        raise ValueError("bad request")

    kind = data.get("kind")
    new = {"kind": kind, "model": str(data.get("model") or "").strip()}
    if len(new["model"]) > 200 or any(c.isspace() for c in new["model"]) or new["model"].startswith("-"):
        raise ValueError("That isn't a model name.")
    key = ""
    if kind == "llm":
        service = data.get("service")
        if service not in llm.SERVICES:
            raise ValueError("Pick a service.")
        new.update(service=service, url=llm.check_url(str(data.get("url") or llm.SERVICES[service]["url"])))
        key = str(data.get("key") or "").strip()
        if key and (len(key) > 1000 or not key.isascii() or not key.isprintable() or " " in key):
            raise ValueError("That isn't a valid key.")
        if action == "models":
            # A stored key is only used for the address it was given for.
            return {"models": llm.list_models(service, new["url"], key or KEYS.get(aid, new["url"]))}
        if not new["model"]:
            raise ValueError("Pick a model.")
        if data.get("access") not in ACCESS:
            raise ValueError("Pick what it may do.")
        try:
            context = int(data.get("context") or 0)
        except (TypeError, ValueError):
            context = -1
        if context and not 2000 <= context <= 2_000_000:
            raise ValueError("Memory must be between 2000 and 2000000 tokens.")
        new.update(access=data["access"], context=context)
    elif kind in CLIS:
        new["effort"] = str(data.get("effort") or "")
        if new["effort"] and new["effort"] not in EFFORTS[kind]:
            raise ValueError("Unknown effort level.")
        # Fixed once added: the chat's memory is kept with the account.
        new["own_account"] = bool(old.get("own_account") if old else data.get("own_account"))
    else:
        raise ValueError("Pick a service.")

    new["name"] = " ".join(str(data.get("name") or "").split())
    if not re.fullmatch(r"[^\W_][\w .+-]{0,23}", new["name"]):
        raise ValueError("Give it a name of at most 24 letters, digits, spaces, dots or dashes.")
    with CONFIG_LOCK:
        taken = {n.lower() for k, n in AGENTS.items() if k != aid} | {"you", "user", "the user", "bridge", "all", "both",
                                                                     "everyone", "team", "the team", "name"}
        if new["name"].lower() in taken:
            raise ValueError("That name is already used. Pick another one.")
        aid = aid or "ai-" + uuid.uuid4().hex[:8]
        if kind == "llm" and (key or not old or old.get("url") != new["url"]):
            KEYS.put(aid, new["url"], key)
        save_config({"ais": {**CONFIG["ais"], aid: new}})
        load_agents()
        for k in SETUP.own(own_accounts()):
            threading.Thread(target=SETUP.check, args=(k,), daemon=True).start()
    return {"ok": True, "id": aid}


def save_config(new):
    """Change settings now and in config.json, keeping what else is in the file."""
    with CONFIG_LOCK:
        write_config(new)


def write_config(new):
    CONFIG.update(new)
    saved = {}
    if CONFIG_FILE.exists():
        try:
            saved = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except ValueError:
            saved = {}
    saved.update(new)
    CONFIG_FILE.write_text(json.dumps(saved, indent=2), encoding="utf-8")


class Handler(BaseHTTPRequestHandler):
    on_phone = False

    def log_message(self, *args):
        pass

    def send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def skip_body(self):
        # Before refusing: closing the connection with unread data would lose the answer.
        length = self.headers.get("Content-Length") or "0"
        self.rfile.read(min(int(length), 100_000) if length.isdigit() else 0)

    def check_origin(self):
        # Only accept requests from this app's own page.
        origin = self.headers.get("Origin")
        host = self.headers.get("Host", "")
        return origin is None or urlparse(origin).netloc == host

    def check_host(self):
        # A website can point its own name at 127.0.0.1 to get in here; its name gives it away.
        if CONFIG["host"] not in LOOPBACK:
            return True
        return (urlparse("//" + self.headers.get("Host", "")).hostname or "") in LOOPBACK

    def do_GET(self):
        path = urlparse(self.path).path
        if not self.check_host():
            return self.send_json({"error": "forbidden"}, 403)
        if path == "/":
            html = (APP_DIR / "ui.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
        elif path == "/api/projects":
            self.send_json({"projects": list_projects(),
                            "clis": {k: bool(shutil.which(k)) for k in CLIS},
                            "ais": public_ais(),
                            "services": {k: {"name": v["name"], "url": v["url"], "local": v.get("local", False),
                                             "get": v.get("get", "")}
                                         for k, v in llm.SERVICES.items()},
                            "settings": {k: CONFIG.get(k, "") for k in SETTING_KEYS},
                            "efforts": EFFORTS,
                            "projects_folder": str(projects_folder()),
                            "version": VERSION})
        elif path == "/api/skills":
            self.send_json({"skills": [{k: v for k, v in s.items() if k != "path"} for s in SKILLS.all()]})
        elif path == "/api/phone":
            self.send_json(PHONE.status())
        elif path == "/api/setup":
            SETUP.refresh_limits()
            self.send_json(SETUP.status())
        elif path.startswith("/api/projects/"):
            pid, *more = path.split("/")[3:]
            p = read_project(pid)
            if p is not None and len(more) == 2 and more[0] == "files":
                return self.send_picture(pid, more[1])
            if p is not None and len(more) in (3, 4) and more[0] == "made":  # the 4th part is the name, for saving
                return self.send_made(made.locate(p["path"], p["messages"], more[1], more[2]))
            if p is None or more not in ([], ["pulls"]):
                return self.send_json({"error": "not found"}, 404)
            if more:
                try:
                    return self.send_json({"pulls": pulls.pull_requests(p["path"], noted_pulls())})
                except ValueError as e:
                    return self.send_json({"pulls": [], "why": str(e)})
            w = WORKERS.get(pid)
            p["team"] = team_of(p)
            p["status"] = w.status if w else "idle"
            p["working"] = w.working() if w else []
            p["research"] = research.view(p, w)
            p.pop("research_dirs", None)
            left = p.get("resting") or {}
            p["resting"] = {a: {"until": resting(a), "waits": bool((left.get(a) or {}).get("jobs"))} for a in p["team"] if resting(a)}
            self.send_json(p)
        else:
            self.send_json({"error": "not found"}, 404)

    def send_picture(self, pid, fid):
        # Only pictures: another file, such as a web page, could act in this app's name if the browser opened it.
        full = "full" in parse_qs(urlparse(self.path).query, keep_blank_values=True)
        path = FILES.path(pid, fid, small=not full)
        kind = path and attach.image_type(path)
        if not kind:
            return self.send_json({"error": "not found"}, 404)
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "private, max-age=86400")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def send_made(self, path):
        """A file the AIs made. ?save sends it to be saved. A video player asks for parts of it."""
        try:
            f = open(path, "rb") if path else None
        except OSError:
            f = None
        if not f:
            return self.send_json({"error": "not found"}, 404)
        with f:
            info, kind = os.fstat(f.fileno()), made.content_type(path.name)
            size = info.st_size
            save = "save" in parse_qs(urlparse(self.path).query, keep_blank_values=True)
            part = made.byte_range(self.headers.get("Range"), size)
            self.send_response(416 if part is False else 206 if part else 200)
            first, last = part or (0, size - 1)
            left = 0 if part is False else last - first + 1
            if part is not None:
                self.send_header("Content-Range", f"bytes {first}-{last}/{size}" if part else f"bytes */{size}")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("ETag", f'"{info.st_mtime_ns:x}-{size:x}"')  # so the parts of a download fit together
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(left))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:")
            self.send_header("Cache-Control", "no-store" if save else "private, max-age=86400")
            # Shown by the browser itself, a page could act in this app's name.
            if save or not kind.startswith(("image/", "video/", "audio/")):
                self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(path.name, safe=""))
            self.end_headers()
            f.seek(first)
            try:
                while left:
                    data = f.read(min(left, 262144))
                    if not data:  # it became shorter meanwhile
                        self.close_connection = True
                        break
                    self.wfile.write(data)
                    left -= len(data)
            except OSError:  # the player or the page has seen enough
                self.close_connection = True

    def receive_file(self, pid):
        """The body is the file itself. ?name= is its name; ?small= means a smaller copy of that picture."""
        ask = parse_qs(urlparse(self.path).query)
        length = self.headers.get("Content-Length") or ""
        try:
            if read_project(pid) is None:
                raise ValueError("not found")
            got = FILES.save(pid, ask.get("name", ["file"])[0], self.rfile, int(length) if length.isdigit() else 0,
                             ask.get("small", [None])[0])
        except (ValueError, OSError) as e:
            self.close_connection = True  # there may be more unread data
            return self.send_json({"error": str(e) if isinstance(e, ValueError) else f"Couldn't save the file: {e}"}, 400)
        return self.send_json(got)

    def do_POST(self):
        if not self.check_host() or not self.check_origin():
            self.skip_body()
            return self.send_json({"error": "forbidden"}, 403)
        parts = urlparse(self.path).path.strip("/").split("/")
        if len(parts) == 4 and parts[:2] == ["api", "projects"] and parts[3] == "files":
            return self.receive_file(parts[2])
        try:
            data = self.body()
        except ValueError:
            return self.send_json({"error": "bad json"}, 400)

        if parts == ["api", "quit"]:
            # A newer copy of Agent Bridge asks this one to close so it can take over.
            if any(w.status != "idle" for w in list(WORKERS.values())):
                return self.send_json({"error": "An agent is working."}, 409)
            self.send_json({"ok": True})
            threading.Thread(target=quit_app, daemon=True).start()
            return

        if parts == ["api", "skills"]:
            action, name = data.get("action"), str(data.get("name") or "")
            try:
                if action == "save":
                    return self.send_json({"ok": True, "name": SKILLS.save(data)})
                if action == "remove":
                    SKILLS.remove(name)
                elif action not in ("on", "off") or name not in [s["name"] for s in SKILLS.all()]:
                    return self.send_json({"error": "bad request"}, 400)
                with CONFIG_LOCK:
                    left = [x for x in CONFIG["skills_off"] if x != name]
                    save_config({"skills_off": left + [name] if action == "off" else left})
                return self.send_json({"ok": True})
            except (ValueError, OSError) as e:
                return self.send_json({"error": str(e)}, 400)

        if parts == ["api", "settings"]:
            new = {}
            for k in SETTING_KEYS:
                v = str(data.get(k) or "").strip()
                if k == "commands":
                    if v not in COMMANDS:
                        return self.send_json({"error": "Commands must be auto or blocked."}, 400)
                    new[k] = v
                    continue
                agent, what = k.split("_")
                if what == "effort" and v and v not in EFFORTS[agent]:
                    return self.send_json({"error": f"Unknown effort level: {v}"}, 400)
                if what == "model" and (len(v) > 80 or any(c.isspace() for c in v)):
                    return self.send_json({"error": "A model name can't contain spaces."}, 400)
                new[k] = v
            save_config(new)
            return self.send_json({"ok": True, "settings": new})

        if parts == ["api", "ais"]:
            try:
                return self.send_json(change_ais(data))
            except (ValueError, llm.ServiceError) as e:
                return self.send_json({"error": str(e)}, 400)

        if parts == ["api", "setup"]:
            name, action = data.get("name"), data.get("action")
            act = {"install": SETUP.install, "sign_in": SETUP.sign_in, "cancel": SETUP.cancel, "check": SETUP.check,
                   "change": SETUP.change_account, "sign_out": SETUP.sign_out}.get(action)
            if not isinstance(name, str) or not act or name not in CLIS and (name not in own_accounts() or action == "install"):
                return self.send_json({"error": "bad request"}, 400)
            if action in ("change", "sign_out"):
                busy = [AGENTS[a] for w in list(WORKERS.values()) for a, lane in list(w.lanes.items())
                        if lane.busy and spec_of(a)["kind"] in CLIS and account_of(a) == name]
                if busy:
                    return self.send_json({"error": f"{busy[0]} is working. Wait until it's done, or press Stop first."}, 409)
            act(name)
            return self.send_json(SETUP.status())

        if parts == ["api", "phone"]:
            action = data.get("action")
            if action == "connect":
                if not PHONE.start(PhoneHandler):
                    save_config({"phone_access": True})
                    PHONE.new_code()
            elif action == "off":
                save_config({"phone_access": False})
                PHONE.stop()
            elif action == "relay":
                try:
                    address = str(data.get("address") or "").strip()
                    address = anywhere.clean_address(address) if address else ""
                except ValueError as e:
                    return self.send_json({"error": str(e)}, 400)
                save_config({"phone_relay": address})
                PHONE.set_relay(address)
                if address and not PHONE.start(PhoneHandler):
                    save_config({"phone_access": True})
            elif action == "remove":
                PHONE.remove(str(data.get("id")))
            else:
                return self.send_json({"error": "bad request"}, 400)
            return self.send_json(PHONE.status())

        if parts == ["api", "projects"]:
            name = (data.get("name") or "").strip()
            # Windows "Copy as path" wraps the path in quotes; drop them.
            raw = (data.get("path") or "").strip().strip('"').strip("'").strip()
            path = os.path.abspath(os.path.expanduser(raw))
            team = data.get("team")
            if team is not None and (not isinstance(team, list) or not team or any(a not in AGENTS for a in team)):
                return self.send_json({"error": "Pick at least one AI."}, 400)
            if data.get("new") and name:  # start from an idea: make a folder for it
                try:
                    inside = choose_folder(data.get("folder") or "")
                    path = new_folder(name, inside)
                except ValueError as e:
                    return self.send_json({"error": str(e)}, 400)
                except OSError as e:
                    return self.send_json({"error": f"Couldn't make a folder: {e}"}, 400)
                if inside != projects_folder():
                    save_config({"projects_folder": str(inside)})  # offered again next time
            if not name or not os.path.isdir(path):
                return self.send_json({"error": "Give a name and a folder that exists (no quotes needed)."}, 400)
            p = {"id": uuid.uuid4().hex[:12], "name": name, "path": path,
                 "sessions": {"claude": None, "codex": None}, "messages": []}
            if team:
                p["team"] = list(dict.fromkeys(team))
            if data.get("new"):
                p["made_folder"] = True
            with STORE_LOCK:
                write_project(p)
            return self.send_json(p)

        if len(parts) == 4 and parts[:2] == ["api", "projects"]:
            pid, action = parts[2], parts[3]
            p = read_project(pid)
            if p is None:
                return self.send_json({"error": "not found"}, 404)
            if action == "send":
                target = data.get("to")
                text = (data.get("text") or "").strip()
                target = "all" if target == "both" else target
                team = team_of(p)
                if isinstance(target, list):
                    target = [a for a in team if a in target] if all(a in team for a in target) else None
                elif target not in (*team, "all", "team"):
                    target = None
                ids = data.get("files") or []
                files = [FILES.get(pid, f) for f in ids] if isinstance(ids, list) else [None]
                if None in files or len(files) > attach.MAX_FILES:
                    return self.send_json({"error": f"Attach the files again, {attach.MAX_FILES} at most."}, 400)
                if not target or not (text or files):
                    return self.send_json({"error": "Pick an AI of this project's team and write a message."}, 400)
                w = worker_for(pid)
                everyone = target in ("all", "team")
                if w.steps.active():  # everyone in the search gets it, so they still know the same
                    add_message(pid, "user", "all", text, live=True, files=files, step="request")
                    return self.send_json({"ok": True, "delivery": w.steps.tell(text, files)})
                found = p.get("research")
                again = found and found["status"] != "done" and re.fullmatch(r"(?i)(please )?(continue|go on|resume|retry|try again)\W*", text)
                if again or data.get("mode") == "explore":
                    try:
                        if again:
                            add_message(pid, "user", "all", text)
                            w.steps.resume()
                        else:
                            who = team if everyone else target if isinstance(target, list) else [target]
                            w.steps.check_start(who)
                            add_message(pid, "user", "all" if everyone else who, text, files=files, step="request")
                            update_project(pid, lambda p: p.update({"mode": "auto", "picked": "auto"}))  # for what comes after it
                            w.steps.start(text, files, who)
                    except (ValueError, OSError) as e:
                        return self.send_json({"error": str(e)}, 400)
                    return self.send_json({"ok": True})
                relay = bool(data.get("relay", True))
                hops = data.get("max_hops")
                hops = None if hops in (None, "") else max(0, min(int(hops), 200))
                mode = data.get("mode") if data.get("mode") in MODES else "auto"
                update_project(pid, lambda p: p.update({"mode": mode, "picked": mode}))
                first = w.first(team) if target == "team" else None
                reached = target if isinstance(target, list) else team if target == "all" else [first or target]
                wait = all(w.lane(a).busy for a in reached)
                msg = add_message(pid, "user", target if target in ("all", "team") or len(reached) > 1 else reached[0], text,
                                  live=any(w.lane(a).job for a in reached), first=first, files=files)
                if wait:  # they read it now, and it is the next step unless they deal with it at once
                    item = {"n": msg["n"], "text": text, "files": files, "to": target, "relay": relay, "limit": hops, "mode": mode}
                    update_project(pid, lambda p: p.setdefault("queue", []).append(item))
                    how = {a: w.lane(a).tell(item) for a in reached}
                    if not w.open:  # they finished just now
                        w.next()
                    return self.send_json({"ok": True, "delivery": how})
                how = w.submit(target, "user", text, relay, hops, mode, files)
                return self.send_json({"ok": True, "delivery": how})
            if action == "open":  # a file the AIs made, with the user's own program
                if self.on_phone:
                    return self.send_json({"error": "Do this on the computer."}, 403)
                path = made.locate(p["path"], p["messages"], data.get("n"), data.get("i"))
                try:
                    if not path:
                        raise OSError("It is no longer in the project's folder.")
                    made.open_file(path)
                except OSError as e:
                    return self.send_json({"error": f"Couldn't open the file. {e.strerror or e}"}, 400)
                return self.send_json({"ok": True})
            if action == "continue":  # a search in steps that was stopped
                try:
                    worker_for(pid).steps.resume()
                except (ValueError, OSError) as e:
                    return self.send_json({"error": str(e)}, 400)
                return self.send_json({"ok": True})
            if action == "queue":  # take a waiting message out, or go on with the next one
                w = worker_for(pid)
                if data.get("remove") is not None:
                    w.unqueue({data["remove"]})
                else:
                    w.next()
                return self.send_json({"ok": True})
            if action == "stop":
                agent = data.get("agent") if data.get("agent") in AGENTS else None
                drop_kept(pid, agent)
                worker_for(pid).stop(agent)
                add_message(pid, "bridge", "user",
                            f"Stop requested{f' for {AGENTS[agent]}' if agent else ''}.", kind="info")
                return self.send_json({"ok": True})
            if action == "folders":  # the user sets them, instead of saying it in a message
                try:
                    main = folders.full(data.get("path") or "", [HOME.resolve()])
                    also = [folders.full(x, [HOME.resolve()]) for x in str(data.get("also") or "").splitlines() if x.strip()]
                    installs = str(data.get("installs") or "").strip()
                    installs = folders.full(installs, [HOME.resolve()]) if installs else None
                    set_folders(pid, {"path": folders.make(main), "also_in": list(dict.fromkeys(folders.make(x) for x in also if x != main)),
                                      "installs": folders.make(installs) if installs else ""})
                except ValueError as e:
                    return self.send_json({"error": str(e)}, 400)
                return self.send_json({"ok": True})
            if action == "team":
                team = data.get("team")
                if not isinstance(team, list) or not team or any(a not in AGENTS for a in team):
                    return self.send_json({"error": "Pick at least one AI."}, 400)
                team = list(dict.fromkeys(team))
                update_project(pid, lambda p: p.update({"team": team}))
                return self.send_json({"ok": True, "team": team})
            if action == "reset":
                agent = data.get("agent")
                if agent not in AGENTS:
                    return self.send_json({"error": "bad agent"}, 400)


                def forget(p):
                    p["sessions"][agent] = None
                    p.setdefault("seen", {})[agent] = len(p["messages"])
                update_project(pid, forget)
                add_message(pid, "bridge", "user",
                            f"{AGENTS[agent]} will start a fresh session next time.", kind="info")
                return self.send_json({"ok": True})
            if action == "session":
                agent, sid = data.get("agent"), (data.get("session_id") or "").strip()
                if agent not in AGENTS or spec_of(agent)["kind"] == "llm" or not sid:
                    return self.send_json({"error": "bad request"}, 400)
                update_project(pid, lambda p: p["sessions"].update({agent: sid}))
                add_message(pid, "bridge", "user",
                            f"{AGENTS[agent]} will continue session {sid}.", kind="info")
                return self.send_json({"ok": True})
            if action == "delete":
                with STORE_LOCK:
                    project_file(pid).unlink(missing_ok=True)
                FILES.remove_all(pid)
                for d in p.get("research_dirs") or []:
                    if Path(d).parent == HOME / "research":
                        shutil.rmtree(d, ignore_errors=True)
                return self.send_json({"ok": True})
        self.send_json({"error": "not found"}, 404)


class Server(ThreadingHTTPServer):
    # On Windows, address reuse lets a second server bind a port that is already in use.
    allow_reuse_address = sys.platform != "win32"
    daemon_threads = True


class PhoneHandler(Handler):
    """What a phone may do: everything in the chat, but not pairing phones or closing the app."""
    protocol_version = "HTTP/1.1"  # keeps the encrypted connection open between requests
    on_phone = True

    def check_host(self):
        return True  # phones use this computer's network address

    def refuse(self, status, error):
        self.close_connection = True  # there may be more unread data
        self.send_json({"error": error}, status)

    def let_in(self):
        path = urlparse(self.path).path.rstrip("/")
        blocked = "/" + path.strip("/") in ("/api/phone", "/api/quit", "/api/ais", "/api/setup")
        signed_in = PHONE.serves(self.server) and PHONE.signed_in(self.headers.get("Cookie"))
        if signed_in and not blocked:
            return True
        self.skip_body()
        if not signed_in:
            self.refuse(401, "This phone isn't connected.")
        else:
            self.refuse(403, "Do this on the computer.")

    def do_GET(self):
        if not self.let_in():
            return
        if urlparse(self.path).path == "/phone/where":
            return self.send_json({"addresses": PHONE.addresses()})
        super().do_GET()

    def do_POST(self):
        if urlparse(self.path).path == "/phone/pair" and PHONE.serves(self.server):
            try:
                size = int(self.headers.get("Content-Length") or 0)
                data = self.body() if 0 < size <= 2000 else None
            except ValueError:
                data = None
            reply = PHONE.pair(data) if isinstance(data, dict) else None
            if reply:
                return self.send_json(reply)
            time.sleep(1)
            return self.refuse(403, "The code is wrong or no longer valid.")
        if self.let_in():
            super().do_POST()


clis.add_folders()
SETUP = clis.Setup(HOME)
SETUP.own(own_accounts())


def set_up_ais():
    """On the first start, install the AIs that are missing. Only once each: someone who removes one
    or can't use it isn't asked again, and the Install button stays."""
    SETUP.check_all()
    if not CONFIG["auto_install"]:
        return
    done = [k for k in CONFIG["auto_installed"] if k in CLIS]
    new = [k for k in CLIS if k not in done]
    if new:
        save_config({"auto_installed": done + new})
    for k in new:
        if not shutil.which(k):
            SETUP.install(k)


PHONE = phone.PhoneAccess(HOME, Server, CONFIG["phone_host"], int(CONFIG["phone_port"]),
                          CONFIG["phone_relay"])


def stop_all_agents():
    with WORKERS_LOCK:
        workers = list(WORKERS.values())
    for w in workers:
        w.stop()


RUNNING = {"server": None}  # the server main() is running, so quit_app() can stop it


def quit_app():
    time.sleep(0.3)  # let the reply reach the newer copy first
    try:
        import webview
        windows = list(webview.windows)
    except ImportError:
        windows = []
    if windows:
        for w in windows:
            w.destroy()  # main() then stops the agents and the server
    elif RUNNING["server"]:
        stop_all_agents()
        RUNNING["server"].shutdown()


def running_version(url):
    """The version of the Agent Bridge running at url: "" if it is older than 1.2.0
    (those don't report one), None if no Agent Bridge is running there."""
    from urllib.request import urlopen
    try:
        with urlopen(url + "/api/projects", timeout=2) as r:
            j = json.loads(r.read().decode("utf-8"))
    except Exception:
        return None
    return str(j.get("version", "")) if "projects" in j else None


def take_over(url, host, port):
    """Ask the older Agent Bridge at url to close, then start on its port.
    Returns the new server, or None if it can't be closed (an agent is working)."""
    from urllib.request import Request, urlopen
    try:
        req = Request(url + "/api/quit", data=b"{}", headers={"Content-Type": "application/json"})
        with urlopen(req, timeout=5) as r:
            r.read()
    except Exception:
        return None
    for _ in range(50):  # wait up to 10 seconds for it to let go of the port
        try:
            return Server((host, port), Handler)
        except OSError:
            time.sleep(0.2)
    return None


def notice_page(text, url):
    return ("<!DOCTYPE html><meta charset='utf-8'><body style=\"font:15px/1.6 system-ui,'Segoe UI',sans-serif;"
            "background:#191918;color:#ececea;display:grid;place-items:center;height:100vh;margin:0\">"
            f"<div style='max-width:480px;padding:24px'><h2 style='margin-top:0'>Agent Bridge {VERSION}</h2>"
            f"<p>{text}</p><p><a style='color:#6fa0ef' href='{url}'>Open the running Agent Bridge</a></p></div>")


def open_window(url=None, html=None):
    """Show the app (or a notice page) in its own desktop window.
    Returns False if pywebview isn't available."""
    try:
        import webview
    except ImportError:
        return False
    storage = HOME / "window"
    storage.mkdir(parents=True, exist_ok=True)
    webview.settings["ALLOW_DOWNLOADS"] = True  # for Save on files the AIs made; it asks where
    webview.create_window("Agent Bridge", url, html=html, width=1280, height=860, min_size=(760, 520),
                          text_select=True)  # pywebview blocks selecting text otherwise
    # private_mode=False keeps the last opened project between launches.
    webview.start(private_mode=False, storage_path=str(storage))
    return True  # the window was closed


def main():
    """Usage: bridge.py [--browser | --no-browser]
    Default: open the app in its own window (needs pywebview), else in the browser.
    --browser: always use the browser.  --no-browser: run the server only."""
    host, port = CONFIG["host"], int(CONFIG["port"])
    headless = "--no-browser" in sys.argv
    window = not headless and "--browser" not in sys.argv
    try:
        server = Server((host, port), Handler)
    except OSError:
        if not window:
            raise
        url = f"http://{host}:{port}"
        running = running_version(url)
        newer = running is not None and version_key(VERSION) > version_key(running)
        taken = take_over(url, host, port) if newer and running else None
        if taken:
            server = taken  # the older copy closed and handed us its port
        elif running is None:
            server = Server((host, 0), Handler)  # port used by something else: pick a free one
            port = server.server_address[1]
        else:
            # Agent Bridge is already open. Never start a second server that would run
            # agents on the same projects; show the running one instead.
            notice = None
            if newer:
                notice = (f"An agent is still working in the older Agent Bridge {running} that's open. "
                          "Wait for it to finish, close that window, then open this app again."
                          if running else
                          "An older Agent Bridge is still running, so this version can't start. "
                          "Close it (in Task Manager, end <b>agent-bridge-windows</b>), then open this app again.")
            if open_window(html=notice_page(notice, url)) if notice else open_window(url):
                return
            webbrowser.open(url)
            return
    RUNNING["server"] = server
    if CONFIG["phone_access"]:
        PHONE.start(PhoneHandler)
    url = f"http://{host}:{port}"
    print(f"Agent Bridge is running at {url}  (data in {HOME})")
    watch_resting()
    if headless:
        SETUP.check_all()
    else:
        set_up_ais()

    if window:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        if open_window(url):
            stop_all_agents()
            PHONE.stop()
            server.shutdown()
            server.server_close()  # free the port at once, for a newer copy taking over
            return
        print("Tip: run `pip install pywebview` to use Agent Bridge in its own window.")
        server.shutdown()
        server = Server((host, port), Handler)  # serve again in the foreground below
        RUNNING["server"] = server

    print("Press Ctrl+C to stop.")
    if not headless:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        stop_all_agents()
        print("\nBye.")


if __name__ == "__main__":
    main()
