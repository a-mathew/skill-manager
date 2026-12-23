# Skill Manager for Claude Code, Codex and Antigravity

[![Tests](https://github.com/a-mathew/skill-manager/actions/workflows/test.yml/badge.svg)](https://github.com/a-mathew/skill-manager/actions/workflows/test.yml)

Check a skill before you install it, choose which of your apps can use it, and remove it cleanly.

A skill is a set of instructions, often with programs, that an AI app such as Claude, Codex or Antigravity follows
on your computer. Most people cannot judge the code of a skill they find on GitHub. With Skill Manager, Claude reads that
code for you, explains in plain words what it found, and installs nothing until you agree. The steps appear in a window
like those of an ordinary installer.

**New: one skill, several apps.** Each skill has a switch for Claude, Codex and Antigravity. For the websites of Gemini,
ChatGPT and Claude, it can make a ZIP file to upload. [How this works](#one-skill-several-apps)

![Someone asks Claude to install a skill. The window checks the files, and the safety report says "Do not install", because the skill sends the user's private login key to a stranger's server and tells Claude not to mention it. The user deletes the download, and nothing was installed.](docs/demo.gif)

*A shortened recording of the real window. The harmful skill was made for this demonstration. A check usually takes a few
minutes.*

## Install

You need [Claude Code](https://code.claude.com/docs), Python 3.10 or newer, and Git. There is nothing else to
install: the helper programs use only what comes with Python. Codex and Antigravity are optional; their symbols appear
if they are on your computer.

Windows (PowerShell):

```powershell
git clone https://github.com/a-mathew/skill-manager "$HOME\.claude\skills\skill-manager"
```

macOS and Linux:

```bash
git clone https://github.com/a-mathew/skill-manager ~/.claude/skills/skill-manager
```

Start a new Claude Code session and type `/skill-manager`. To update later, run `git pull` in that folder.

## Use

Type a command, or say what you want in your own words, for example "Is this skill safe?" with a link.

| Command | What it does |
|---|---|
| `/skill-manager` | Opens the window with everything you have installed |
| `/skill-manager install LINK` | Downloads, checks, reports, and installs after your approval |
| `/skill-manager scan LINK` | Only checks |
| `/skill-manager test LINK` | Also tries it in a sandbox, cut off from your files and the internet |
| `/skill-manager scan` | Looks for warning signs in all installed skills |
| `/skill-manager update NAME` | Looks for a newer version and checks it before replacing yours |
| `/skill-manager check NAME` | Checks an installed skill again |
| `/skill-manager disable NAME`, `enable NAME` | Switches a skill off and on without deleting it |
| `/skill-manager uninstall NAME` | Removes it, with or without keeping a copy |
| "Use NAME in Codex too", in your own words | Switches a skill on in another app, like its symbol in the window |
| `/skill-manager restore NAME` | Brings back the kept copy |
| `/skill-manager adopt NAME` | Records the files of a skill, so that you are told when they change |
| `/skill-manager context` | Shows how much of Claude's context each skill uses |
| `/skill-manager rules` | Stops Claude from opening saved passwords and keys, or undoes that |
| `/skill-manager info NAME`, `downloads`, `history`, `help` | One skill in detail, stored downloads, what was done, all commands |

`LINK` can be a GitHub address, `owner/name`, a folder inside a project, or a folder on your computer.

![The Installed page. Next to each skill are the symbols of Claude, Codex and Antigravity; a tick shows the apps that can use it.](docs/installed.png)

## One skill, several apps

Next to each skill are the symbols of Claude, Codex and Antigravity. Press one to switch the skill on or off in that app.

- A skill is stored once, so an update reaches every app. Claude and Codex are pointed to it with a link, Antigravity
  with a line in its `~/.gemini/config/skills.json`.
- Nothing is shared until you press a symbol. A separate copy that an app already has is left alone.
- Antigravity also reads what is stored directly in the folder of Codex (`~/.agents/skills`), so such skills show as on in
  both. If you switch one of the two off, Skill Manager moves the files so that only the other app finds them.
- Some guides use things only Claude has. The window tells you when a skill may work only partly elsewhere.

The websites of Gemini, ChatGPT and Claude cannot read your computer. Under **Details**, **Prepare** makes a ZIP file that
you upload there yourself, and lists what may not work. Hidden files and key files are left out.

To use Skill Manager itself from Codex, press the Codex symbol next to it, then type `$skill-manager` in Codex.

## What happens when you install something

1. **Download.** The project is stored apart from your skills. Nothing in it is run.
2. **Safety check.** Built-in checks look for known warning signs, such as hidden text, programs that start by
   themselves, or access to passwords. Claude then reads the code and judges it, because most warning signs turn out
   to be harmless.
3. **Report.** You see a verdict, the reasons, who made it, and what could not be checked.
4. **Options.** You choose which skills you want and where they go. If the skill contains programs, you can try it in
   the sandbox first.
5. **Install.** You see what will be copied. Nothing is copied before you press Install.

You can stop at any point. Cancel deletes the download, and Close keeps it for later.

When there is no clear danger, the report names what to watch out for:

![The safety report for a project with two skills. The verdict is "Install only with precautions", followed by the reasons.](docs/report.png)

![The Scan for threats page. One skill is marked as serious, with the file and the line that caused it.](docs/scan.png)

## Privacy

Skill Manager has no server, no account and no usage tracking. The window is a page that only your own computer can
open. These connections are made:

- **GitHub**, to download the project you name and look up its age, stars and owner. Your login is not used unless you
  ask for it, for example for a private project.
- **Claude**, as in any Claude Code session. The code it reads becomes part of your conversation with Claude. If you run
  Skill Manager in Codex or Antigravity, this applies to that app instead.
- **osv.dev**, only if you install the optional scanner below. The scanner looks up known security problems there,
  using the names and versions of the packages a project needs.

Records, reports and downloads stay on your computer in `~/.claude/skill-manager`.

## Limits

- A check lowers the risk. It does not prove that something is safe, and Claude can be wrong.
- Sharing was tested on Windows with Claude Code, Codex 0.173 and Antigravity 2.37. On macOS and Linux only the automatic
  tests are run. The ZIP files follow the instructions of the websites, but no upload has been tried yet.
- The protection rules cover Claude's own way of opening files. A program that Claude starts can still open whatever
  your user account can.
- Plugins are listed, but you switch them on or off and remove them in Claude itself. The scan of installed skills
  does not cover them.
- A trial in the sandbox covers a few minutes and only what was tried. Windows programs cannot be tried there.

## Optional extras

**A second scanner.** If [SkillSpector](https://github.com/NVIDIA/SkillSpector) by NVIDIA is installed, Skill Manager
uses it in addition to its own checks. It needs Python 3.12 or newer:

```bash
pipx install skillspector
```

**The sandbox.** It needs Linux, or WSL on Windows, and two small programs. On Ubuntu:

```bash
sudo apt install bubblewrap strace
```

If you have several Linux systems in WSL, name the one to use in the environment variable `SKILL_MANAGER_WSL_DISTRO`.
There is no sandbox on macOS.

## Systems

| | Windows | Linux | macOS |
|---|---|---|---|
| Check, install, uninstall | Yes | Yes | Yes |
| Window | Yes | Yes, with a desktop | Yes |
| Sandbox | With WSL | Yes | No |

The window looks best in Chrome, Edge or another browser of that family, which can show it without tabs and an address
bar. Otherwise it opens as a normal browser tab. Without a desktop, Claude asks the same questions in the chat.

Skill Manager was built and tried by hand on Windows, and also tested on Ubuntu. On macOS only the automatic tests
have been run. Reports from Mac users are welcome.

## Remove Skill Manager

1. If you added protection rules and do not want to keep them, undo them under Protection.
2. Switch on, for Claude, every skill you want to keep. Skills that are off, or on only in another app, can be stored in
   the folder you delete in the next step. Switch Skill Manager itself off in Codex and Antigravity.
3. Delete the folders `~/.claude/skills/skill-manager` and `~/.claude/skill-manager`. If you used the sandbox, also
   delete `~/.skill-manager` (on Windows, inside WSL).

## For developers

`SKILL.md` is the guide Claude follows, `references/` holds the parts it reads when needed, `scripts/` the helper
programs, and `assets/wizard.html` the window. The tests need only Python and work in temporary folders:

```bash
python -m unittest discover -s tests
```

To report a problem, open an issue. Please leave out private paths, names and keys.

## Licence

[MIT](LICENSE). This is an independent project. It is not made or endorsed by Anthropic or NVIDIA.
