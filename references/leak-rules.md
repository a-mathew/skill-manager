# Protection rules

Lines in Claude's own settings file (`permissions.deny`) that make Claude refuse to open certain files, whoever or
whatever asks: the user, a skill, or text hidden in a web page.

**Standard** (`core`): saved logins and keys in the home folder: SSH, cloud services, Git and GitHub, package sites,
the system's password store, Claude's own login, browsers' saved passwords and cookies. No cost in daily use.

**Strict**: also key files inside the user's projects (`.env`, certificates), and changes to files that run when a
terminal opens. The cost: Claude also refuses when the user asks it to work on a `.env` file.

**They can be undone.** `go rules` has an Undo button that takes out exactly the lines Skill Manager added, after a
confirmation, and leaves the user's own rules alone. The settings file is backed up before every change. Changes
apply from the next session. Only the user presses Undo: there is no command for it, so that nothing a downloaded
project says can lead to protection being removed. In the chat, `rules how-to-remove` lists the lines.

**What they do not stop.** They cover Claude's own file tools and the common commands for showing a file. A program
that Claude starts can still open whatever the user's account can. Against that the defences are reading the code
first, the sandbox, and `run-clean`. Secrets pasted into a conversation are not covered either.

Adding rules changes settings, so it needs its own yes, separate from installing.
