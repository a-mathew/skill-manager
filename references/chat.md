# Working without the window

Used with `--no-ui`, or when an answer says `window: false`. Same steps, same promises; you ask the questions.
`sm.py` below stands for the full helper command. Commands that install, delete or change settings return a plan
first and act only with `--yes`. Show the plan in plain words, get the yes, then add `--yes`.

## Installing

1. `sm.py go install LINK --no-ui`. If it returns `choose`, ask which skills are wanted and run what `next` says.
2. Judge the code (`review.md`) and give the report in one message, about a screen long: verdict and reason; what
   it is and who made it; what it can reach on the computer; what you found; what was not checked. End with the
   preview and one question: where the files go, that nothing runs, how to remove it, "Shall I install it?"
3. After the yes, for each skill:
   `sm.py place --session ID --verdict safe|caution|unknown --reason "One sentence" --yes`
   with `--apps claude,codex,antigravity` for the apps the user wants (Claude alone if left out), `--part NAME` when there are several, `--scope project --project FOLDER` for one project only, `--replace`
   to replace a skill of the same name. Without `--yes` it returns the plan.
4. If the user declines or cancels, ask once whether the download should go too. If yes: `sm.py go cancel --session ID` deletes the download and its reports.

## The rest

| Task | Command |
|---|---|
| See what is installed, one item, stored downloads, history | `go list`, `go info NAME`, `go downloads`, `go history`, each with `--no-ui`. `made_by` in the list separates Anthropic's own from others; pass on its remarks ("says it is by" is a claim, not proof). Plugins are listed too, but the user switches and removes them in Claude itself |
| Look for threats in all installed skills (not plugins); context per skill | `go scan --no-ui` (automatic check only, many false alarms; `minor` means only the guide text mentions it. Name the file and line), `go context --no-ui` |
| Switch on or off, bring back, put on record | `go enable\|disable\|restore\|adopt NAME --no-ui` (acts at once; the request is the yes). Works for every installed skill, also one installed some other way |
| Which apps have a skill; share it; ZIP for a website | `available_in` in `go list --no-ui`; `share NAME --app APP [--off]` (acts at once; the request is the yes); `pack NAME --for gemini\|chatgpt\|claude` |
| Uninstall | `remove NAME [--purge]` for the plan, then with `--yes`. Name changed files and `possible_leftovers`; each leftover needs its own yes, then `delete-folder PATH --yes`. With `--purge`, say that it cannot be undone and ask once more |
| Protection rules | `rules status`, `rules apply --level core\|strict`, then with `--yes` after a separate yes. `rules how-to-remove` lists the lines for the user to delete |
| Sandbox trial | `sandbox.md` |

Delete only with these commands. They refuse broad places such as the home folder, which a mistyped command would
not. Without `--purge`, an uninstalled item can be restored.
