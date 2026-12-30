<img src="assets/logo.svg" alt="" width="96">

# Agent Bridge

A small app on your own computer where a **team of AIs** work together, with one chat per project. **Claude** and **Codex** are built in, and you can [add as many others as you like](#build-your-team): local models (Ollama, LM Studio) and cloud models (OpenAI, Gemini, OpenRouter and more).

- Send a message to one AI or to the whole team. The app runs them in the project's folder, or in any other folder you tell them to use.
- With **auto-relay** on, each reply goes straight to the next AI in the team. Codex proposes a change, Claude reviews it, Codex answers, and so on.
- You don't have to choose what kind of work it is. In the default mode, **Let the team decide**, they answer, research or build, whatever each part needs, and change over by themselves. They can also start the [idea search](#find-ideas-in-steps) and then build the result. To limit them to one kind of work, pick another **mode**:
  - **Build together**: they split the work, write the code, run the tests and review each other's changes. When one says it's finished (`[DONE]`), another checks the work before the relay stops.
  - **Find ideas or opportunities**: a search in six steps, see [Find ideas in steps](#find-ideas-in-steps).
  - **Research or develop an idea**: they look things up on the web, question each other, improve the idea and write the result, with its sources, in a file in the project. Another AI checks it before they stop. Claude and Codex can search the web; models you add can't, so they give their view and leave the facts to the others.
  - **Discuss only**: they talk and plan without changing files. One `[DONE]` stops the relay.
- If an AI needs a decision only you can make, it ends with `[ASK USER]` and a question. The question is highlighted, the relay waits, and the reply box is pointed at that AI.
- If the connection is lost, the app tries again after 15 seconds, 1 minute and 3 minutes, and the AI goes on where it was.
- They go on until the work is finished, without asking you to continue. After many messages (30, or 14 in Research and 6 in Discuss) the app has them check what is still missing. If they still aren't finished after six such rounds, they stop with a report of what works and what is missing. **Max messages** sets a lower limit; **Stop** ends it at once.
- If an AI can't go on, for example because its usage limit is reached, a teammate takes over its work. For Claude and Codex the app says until when it rests, for example "Codex is resting until 9:24 PM", and brings it back by itself at that time. If nobody else can go on, the work waits for it, also when you close the app meanwhile; **Don't go on** cancels that. To try it sooner, for example after buying credits, write to it with `@Codex`.
- Each project keeps a session for each AI, so they all remember the conversation between messages.

It works on Windows, macOS and Linux, and you can use it [from an Android phone](#4-use-it-from-your-phone). The installer brings everything the app needs, and the app installs Claude Code and Codex for you.

## Download

Get the installer from the [latest release](https://github.com/j0E9/agent-bridge/releases/latest). You don't need Python, Node.js or npm.

- **Windows:** `agent-bridge-windows-setup.exe`. Double-click it. It needs no administrator. If Windows SmartScreen warns you, click **More info → Run anyway** (the app isn't code-signed).
- **Mac (Apple silicon):** `agent-bridge-macos.dmg`. Open it and drag Agent Bridge to Applications. The app isn't signed by Apple, so the first time macOS stops it: open **System Settings → Privacy & Security** and click **Open Anyway**.
- **Linux (Ubuntu, Debian, Mint):** `agent-bridge-linux.deb`. Double-click it, or run `sudo apt install ./agent-bridge-linux.deb`. The app opens in your browser; close its terminal window to stop it.
- **Android phone:** `agent-bridge-android.apk`. It controls Agent Bridge on your computer; see [step 4](#4-use-it-from-your-phone).

To run it without installing, use `agent-bridge-windows.exe`, `agent-bridge-macos` or `agent-bridge-linux` (on Mac and Linux, run `chmod +x` on it first).

## 1. One-time setup

1. Open Agent Bridge. If Claude Code or Codex is missing, it installs them by itself, with each maker's own installer. This happens once and takes a few minutes. To prevent it, set `auto_install` to `false` in the config file.
2. Press **Sign in to Claude** and **Sign in to Codex**. Each opens a terminal window that runs the sign-in command, and your browser, where you sign in with your own account. Agent Bridge never sees your password. You can use only one of them if you like.

**To change the account,** press **Account** next to Claude or Codex, then **Change account**. The same sign-in window opens, where you sign in with the other account. If your browser is still signed in with the old account, sign out on the Claude or ChatGPT website first. **Sign out** is there too, for when you stop using a computer. Both wait until that AI isn't working, and they change the account for the whole computer, not only for Agent Bridge.

**To use more than one account at the same time,** for example two Codex accounts and one Claude:

1. Press **Add account** at the top left, choose Codex or Claude Code, and give it a name such as *Codex 2*.
2. Press **Sign in to Codex 2**. If your browser is still signed in to your other account, sign out on that website first. The app warns you if two of them have the same email.

Each one is a teammate of its own: they can work at the same time, and you can write to one with `@Codex 2`. Changing or signing out one doesn't touch the others. An added account starts with default settings, so your own Claude Code or Codex settings, skills and connected tools don't apply to it. The app never moves work to another account by itself when one reaches its limit. Use only your own accounts, and not to get around usage limits: the terms of OpenAI and Anthropic don't allow that.

Other AIs: press **Add an AI**. To change a key later, press **Edit** next to the AI. For cloud services there is a link to the page where you sign in and get a key; for Ollama and LM Studio, a link to get the program.

## 2. Start the app

Open **Agent Bridge** from the Start menu (Windows), Applications (Mac) or your app list (Linux).

- **To update,** download the new installer and run it. Close Agent Bridge first. Your projects, chats and sign-ins stay.
- **To remove it,** uninstall it like any other app. Your projects and chats stay in `~/.agent-bridge/`, and Claude Code and Codex stay installed.

### Run it from source

This needs Python 3.9 or newer. Download this repository, then:

- **Windows:** double-click `start-windows.bat`
- **Mac:** double-click `start-mac.command`. If macOS blocks it, right-click it and choose **Open**.
- **Linux:** run `./start-linux.sh`

The app opens in its own window if `pywebview` is installed (`pip install pywebview`); otherwise your browser opens at **http://127.0.0.1:8765**. Keep the terminal window open while you use the app.

### Good to know

- `--browser` always uses the browser.
- `--no-browser` runs only the server, for example on another machine.
- Opening the app a second time shows another window onto the same app, so two copies never run agents on the same project.
- Opening a **newer** version while an older one (1.2.0 or later) is open closes the older one and takes over, unless an agent is still working in it. A version older than 1.2.0 can't be closed this way: the new app tells you to close it first.
- The version you're running is shown next to the name, top left.

## 3. Use it

**Start from nothing:** click **Start something new**, type your idea or question, and leave **Let the team decide** or choose what they should do. Under **Folder**, choose where its files go: the app makes a new folder for the project inside it and remembers your choice. Then the team starts.

**Work on something you already have:** under **Use an existing folder**, give it a name and paste the folder path, for example `C:\Users\you\projects\ai-stock-manual` or `/Users/you/projects/ghost`.

**Change the folder at any time:** a project isn't tied to the folder it started in. Say it in a message, for example:

- `Work only in E:\Shop from now on.` The team moves there, and the folder is made if it doesn't exist.
- `Use the E drive and don't install anything on C:.` Programs, downloads, temporary files and the caches of npm, pip and similar tools then go to a folder on E:. Something that only works on C: may still go there, and the team tells you.
- `Also change the files in E:\Shop-API.` The team may then change files in both folders.

The team can read files in any folder without this. It keeps to your choice until you change it, and the chat shows each change. The AIs can't pick a place themselves: it must be a folder or drive you named. A whole drive, your home folder and system folders can't be used. You can see and change the folders with **Folders** at the top. Files you already have are not moved.

Then write messages in the chat and press **Enter** to send (Shift+Enter starts a new line). Each message shows who sent it and to whom.

**Who is a message for?** Type `@` and pick a name, or click a name below the message box:

| You write | Who works on it |
|---|---|
| No name | The team. One AI reads it first and decides with the others who does what |
| `@Claude ...` | Only Claude |
| `@Claude @Qwen ...` | Only those two, together |
| `@everyone ...` | All of them, starting at the same time |

If an AI asked you a question, a message without a name answers it. The line next to the names always shows where your message will go.

**Messages while they work:** just send. The AI at work reads your message at once. If it changes the current work, it acts on it now. A separate task waits under **Next steps** above the send button and starts by itself when the work is finished, or a free teammate takes it. You can remove a step there. The list survives closing the app; after **Stop** or an error, press **Start now**. An AI that is free and that you mention starts right away. **Stop** in an AI's panel stops only that one.

**How much is left:** at the top left, Claude and Codex show how much of their limits is left, usually for 5 hours and for the week. Point at it to see when it starts again. Both tell a percentage, not a number of tokens, and it can be a few minutes old. Models you add don't tell what is left, and the phone doesn't show it.

**Example:** *"@Codex @Claude Codex proposes a new start page, Claude reviews it."* Codex replies, the app passes the reply to Claude, and Claude's answer goes back to Codex.

### Skills

A skill is a short guide that tells the AIs how to do one kind of work well. They see the list with every message and read a guide only when their work needs it, so skills cost few tokens. Open **Skills** at the left to read them, turn them on or off, or add your own.

| Skill | What it is for |
|---|---|
| `save-tokens` | Doing the same work with fewer tokens. It goes along with every message |
| `plan-big-work` | Cutting large or unclear requests into steps that can be checked |
| `design-screens` | Apps, websites and logos that look well made |
| `android-app` | APKs that install, update and work on a real phone |
| `fix-bugs` | Finding the real cause before changing code |
| `test-for-real` | Trying the finished thing the way people use it |
| `review-code` | Checking changes before they are finished or merged |
| `keep-data-safe` | Logins, personal data, identity papers, payments and keys |

- **To ask for one,** write `/` and its name in your message, for example *"/fix-bugs the app closes when I press Book"*.
- **Your own:** press **Add your own**, give it a name, say when to use it and what to do. You can also paste a `SKILL.md` file made for Claude; files that belong to it are not taken along. Only paste skills you trust: the AIs do what they say. Yours are kept in `~/.agent-bridge/skills/own`.
- Local models get a skill only when you name it. The idea search doesn't use skills.

### Find ideas in steps

Use this mode to look for a startup idea, a problem worth solving or a new product. It needs at least two AIs.

1. **Discover:** each AI searches on its own, from a different side (Claude starts with customers and markets, Codex with technology).
2. **Collect evidence:** each looks into its best finds, with links.
3. **Question each other:** only now do they see each other's findings.
4. **Improve the best ideas:** one AI combines the strongest evidence into a shortlist.
5. **Challenge the shortlist:** each judges every idea on its own.
6. **Final report:** the answer, the doubts, and a cheap first test for each idea.

- The app keeps them apart, not only their instructions: each works in its own folder with a fresh memory, and a step starts only when everyone has finished the one before. They aren't told where the others work, but the folders aren't locked.
- "I found no evidence" counts as **unverified**, not as rejected. A rejection needs a source, and the report shows where the AIs disagree.
- It can still end without a strong idea. Then you get the best leads and what each one lacks. Strict rules in your request, such as "reject everything that already exists", count: leave them out if you want more ideas.
- All results are in the project's `research` folder, the answer in `final-report.md`.
- It takes much longer than a normal question (at least ten turns) and uses more of your limits. You can write something in between: everyone in the search gets it. After **Stop**, an error or closing the app, press **Continue the search**.

### Build your team

1. On the computer, click **Add an AI** under **AIs** and pick a service:
   - **On this computer (free, private):** [Ollama](https://ollama.com) or [LM Studio](https://lmstudio.ai). Start it first; the app then lists the models you have.
   - **Cloud:** OpenAI, Google Gemini, OpenRouter, DeepSeek, Groq, Mistral, xAI, or any other service with an "OpenAI-compatible" address. You need an API key from that service: click the **Sign in to ... to get a key** link, make a key there and paste it. The service may charge you.
   - **Another Claude or Codex**, with its own account or the one you already have, and its own model if you like.
2. Choose what it may do: read files, change files, or also run commands.
3. Click **Team** at the top of a project to choose who takes part. New AIs join the open project by themselves.

With auto-relay on, they take turns in the team's order, and each one hears what the others said. An AI can also name the teammate who should go next.

- **Pick local models that support tools**, for example `qwen2.5`. Models without tool support can only talk. Small models make mistakes, so keep a stronger AI in the team to check their work.
- **What really changed:** messages from added models show which files they changed, or *no files changed*, whatever the text says. Their teammates are told too.
- **Limits:** added models can read files in any folder, except password or key files such as `.env` and the places where programs keep sign-ins. What a cloud model reads goes to its service. They can only change files in the folders the team works in, and can't replace a file they haven't read. In Discuss mode they can only read. These limits don't apply to commands: one that may **run commands** can reach your whole computer, and no reviewer checks its commands. This is off unless you choose it.
- **Privacy:** a cloud model receives the messages and the files it reads. A local model keeps them on your computer, but its replies still go to its teammates.
- **API keys** are stored apart from the settings, are never shown again and can't be entered from a phone. On Windows they are encrypted for your account; on Mac and Linux only your user can read the file.

### Session buttons

- **Reset** starts a fresh session for that AI in this project.
- **Use ID** (Claude and Codex) continues a session you already have. Paste a Claude session ID (from `claude --resume`) or a Codex session ID (from `codex resume`).

## 4. Use it from your phone

The Android app shows the same chat on your phone: read what the AIs are doing, send messages, answer questions and press Stop. The AIs still run on your computer.

1. On the phone, download `agent-bridge-android.apk` from the [latest release](https://github.com/j0E9/agent-bridge/releases/latest) and open it. Android asks you to allow installing from your browser. It needs Android 8 or newer.
2. On the computer, click **Connect a phone** under **Phone**. If Windows asks about the firewall, allow **private networks**.
3. In the phone app, tap **Scan the code**, or type the address and code.

- **Keep Agent Bridge open and the computer awake.** The phone can't wake it.
- **Same Wi-Fi, or any network:** without setup, phone and computer must be on the same Wi-Fi. To use mobile data or another Wi-Fi, see below. Don't open the port on your router.
- **Security:** phone access is off until you turn it on. The connection is encrypted, each code works once and for 10 minutes, and the phone only accepts the computer it was paired with. A connected phone can have the AIs change files and run commands, so treat it like a key: if you lose it, click **Remove** next to it on the computer.
- **From source:** run `pip install cryptography segno` first.

### Build an Android app and install it from the chat

Ask the team for the app, for example `Build a shopping list app for my phone and give me the APK.` The computer builds it, and the reply shows the app with two buttons:

- **Install** fetches the app and opens Android's own install screen. The first time, Android asks you to allow installing from Agent Bridge. Google Play Protect may also offer to scan the app, because it is new to Google: choose **Scan app**, or **More details** to install it without a scan. This also works away from home. If the connection breaks for a moment, the download goes on where it stopped (needs version 1.21.2 or newer of the phone app).
- **Save** keeps the APK as a file, for example to share it.

This needs no cable. To update, ask for a change and press **Install** on the new reply. If Android says that the app conflicts with the one you have, that one was signed with another key: remove it first, which also deletes its data. The computer needs the Android build tools; the team installs them if they are missing.

### Use the phone from anywhere

Your phone can't call your computer directly from another network. So both call a small **relay** that runs in your own Cloudflare account. The free plan is enough for normal use.

1. Make a free account at [cloudflare.com](https://dash.cloudflare.com/sign-up).
2. Install [Node.js](https://nodejs.org), download this repository, and run this in its `relay` folder:
   ```
   npx wrangler login
   npx wrangler deploy
   ```
   The first command opens Cloudflare in your browser, where you allow it. The second shows your relay's address, for example `https://agent-bridge-relay.your-name.workers.dev`.

   On a new account, first open **Compute → Workers** once on [dash.cloudflare.com](https://dash.cloudflare.com). Cloudflare then picks the `your-name` part, often from your email address. If you want another name, change it there before you connect a phone. A new address can take a few minutes to start working.
3. In Agent Bridge on the computer, under **Phone**, click **Set up** next to **From anywhere** and paste the address. Wait until it says **on**.
4. Click **Connect a phone** (or **New code**) and scan the code. A phone that is already connected learns about the relay the next time it opens on your Wi-Fi.

- **Your computer stays closed to the internet.** It only calls out to the relay.
- **The relay can't read anything.** The connection is encrypted between phone and computer, and the phone only accepts your computer. The relay, and so Cloudflare, can see when they connect and how much they send.
- **The relay belongs to the first computer that connects to it,** so set it up right after making it. For another computer, or if you deleted `~/.agent-bridge/phone`, make a new relay: change `name` in `wrangler.toml` and deploy again.
- **At home the phone still connects directly** when that works, which is faster.

## Things to know

- **Claude and Codex can change files and run commands** (tests, builds) in the project folder. Each command is checked by the tool's own automatic reviewer (Claude `--permission-mode auto`, Codex `--approve-for-me`). To stop them running commands, set **Commands** to *Blocked* under **Speed**. Use Git so you can review or undo changes.
- **While an AI works** you see a live panel with a timer and what it's doing now ("running npm test", "editing app.py"). When Claude waits for a long job it left running, such as a big calculation, the panel says so, with the job's name and how long it has been running. You already see what Claude wrote, and it goes on by itself when the job is done. Meanwhile it can still read new messages, and what it asked a teammate to do starts at once. A server that Claude started for your app doesn't hold anything up: the answer comes at once and the server stays on.
- **You can see which answer counts.** When the work is over, the answer is marked **Final answer** in green, with a **Copy answer** button, and the AIs' talk is folded away above it. If the work stopped early, the chat says there is no final answer yet.
- **Attach pictures and files** with **Attach files**, by pasting a picture, or by dropping files on the window. A message can have 10 files of up to 25 MB each. Claude and Codex open them on your computer. Other AIs get pictures and text files in the message; one that can't see pictures is told to ask a teammate. The files are kept in `~/.agent-bridge/files/`, not in your project. On a phone this needs version 1.11.0 or newer of the phone app.
- **Get pictures, videos, PDFs and other files.** Ask for one in Build or Research mode. The team saves it in the project folder and it shows up in the chat: pictures, videos and sound play right there, and every file has **Open** and **Save**. Codex can create pictures from a description; Claude and Codex make PDFs, documents and simple videos (moving text, slides, charts) with the tools on your computer. Realistic AI video needs a separate service. The chat shows the file as it is now, so an old message shows the new version if the team changes the file. Saving on a phone needs version 1.12.0 or newer of the phone app.
- **Apps should look and feel finished, not only work.** For a new app, website or game, the AIs first look at leading products of the same kind and plan every screen. A phone app is built as a real app, not as a website in a shell. Another AI then uses it as a strict customer and sends back what looks cheap or unfinished. You get pictures of the main screens. This takes longer and uses more of your limits than a quick version; ask for "a quick draft" if that is enough.
- **Finished work becomes a pull request.** When the project is on GitHub, the AIs put their work on a branch, send it to GitHub, open a pull request and give you the link. They don't merge it unless you ask. Write "no pull request" if you don't want one.
- **Pull requests** (at the top of a project) lists the project's newest pull requests on GitHub, each with a **Created by** tag: Claude, Codex, another AI, you or someone else. The app notes when an AI opens one. For older ones it goes by the signature in the text, so one that an AI opened without a signature shows your name. It needs GitHub's [`gh` tool](https://cli.github.com), which Agent Bridge doesn't install: get it there, then run `gh auth login` once in a terminal.
- **Replies are written for you, not for programmers.** They start with the result, then say what was built, how it works and what was checked. Details meant for the other AI are folded away, and long reports go in a Markdown file in the project.
- **Diagrams:** when you ask for one, or when software or a process is hard to understand without it, the AI adds a flowchart (`mermaid` syntax) and the app draws it. Anything the app can't draw is shown as text.
- **Every message between the AIs uses your Claude, Codex or cloud usage.** Local models are free. Set **Max messages** if you want to keep usage down.
- **All AIs can work at the same time in one project.** Local models share your computer's memory, so several large ones may be slow. They are told to split the files between them and tell each other who edits what, but nothing locks the files. Use Git, and mention one AI at a time if you want strict turns.
- **Your data** (projects and chat history) is stored in `~/.agent-bridge/`.
- **The app only listens on your own computer** (127.0.0.1) unless you turn on phone access. Then only phones you connected can use it. With **From anywhere** it also stays connected to your relay.

## Settings

Edit `~/.agent-bridge/config.json` and restart the app:

| Setting | Default | What it does |
|---|---|---|
| `port` | `8765` | Port the app runs on |
| `timeout_minutes` | `30` | Stop an AI after this long with no activity. There is no limit while it keeps working |
| `claude_args` | `["--permission-mode", "acceptEdits"]` | Extra arguments for `claude` |
| `codex_new_args` | `["--sandbox", "workspace-write"]` | Extra arguments when starting a Codex session. With anything other than `--sandbox` here, Codex runs through `codex exec` and can't take messages while it works |
| `codex_resume_args` | `[]` | Extra arguments when continuing a Codex session |
| `claude_model`, `codex_model` | `""` | Model to use; empty means the tool's default |
| `claude_effort`, `codex_effort` | `""` | Reasoning effort; lower answers faster |
| `commands` | `"auto"` | `auto`: commands are checked by each tool's auto-reviewer. `blocked`: commands that need approval are refused |
| `projects_folder` | `""` | Where **Start something new** makes its folders. The app saves your last choice here; empty means `Agent Bridge` in your home folder |
| `auto_install` | `true` | Install Claude Code and Codex on the first start if they are missing |
| `ais` | `{}` | The AIs you added. Change them in the app |
| `phone_access` | `false` | Whether phone access is on. The app changes this for you |
| `phone_port` | `8766` | Port for phones |
| `phone_relay` | `""` | The address of your relay, to use the phone from anywhere. Change it in the app |

You can change the model, effort and commands settings in the app under **Speed**, without restarting.

## Troubleshooting

- **Claude or Codex won't install:** press **Install** again; the reason is shown under its name. You can also install it yourself ([Claude Code](https://code.claude.com/docs/en/setup), [Codex](https://developers.openai.com/codex/cli)), then restart the app.
- **"Can't reach 127.0.0.1:11434":** Ollama isn't running. Start it, then try again.
- **A local model forgets things or ignores its tools:** raise its **Memory** if your computer has room, or use a larger model.
- **"Not logged in":** press **Sign in** at the top left, or run `claude auth login` or `codex login` in a terminal.
- **The phone can't reach the computer:** check that Agent Bridge is open and both are on the same Wi-Fi (not a guest network, which often blocks this). On Windows, allow Agent Bridge for private networks in the firewall settings. On mobile data or another Wi-Fi, the phone needs [your own relay](#use-the-phone-from-anywhere).
- **Port already in use:** change `port` in the config file.
