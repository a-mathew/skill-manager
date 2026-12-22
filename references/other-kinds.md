# Plugins, connectors and programs

Installing a skill copies files. These have to run their own setup, which is when most harmful software acts. The
check and the report are the same. Then put every step into `install_plan`, exact commands in order; the window
shows them and asks. After `approved_plan` comes back, run those steps and no others. If a step fails or needs a
change, ask again.

**Always**: run steps one at a time through `sm.py run-clean --cwd FOLDER -- COMMAND`, which hides keys stored in the
computer's settings. Never use administrator rights for a downloaded project, and never feed a download straight
into a command interpreter. Install from the checked copy in `folder`, not from the internet address, which may be
newer than what was checked. The user types any key themselves, never in the chat.

**Plugin**: read its hooks and connectors first and describe each, because they act without being asked. Install with
Claude Code's own commands, adding the checked folder as a source (`claude plugin --help` shows the current form).

**Connector (MCP server)**: a program that runs with the user's access while Claude is open. Show the exact entry it
adds to Claude's settings (`claude mcp --help`), and suggest a separate key with the least access that works.

**Program**: say how many add-ons it downloads and which run setup code. Suggest a sandbox trial.
- Copy the checked files to `apps/NAME` in the records folder (`sm.py paths`), so removal is one folder.
- `sm.py snapshot take before FOLDERS`, install, `snapshot take after FOLDERS`, `snapshot diff before after` shows what
  the installer left elsewhere.
- Node: `npm ci --ignore-scripts`. If it then fails, name the add-on that needs its setup and let the user decide.
  Python: `python -m venv .venv` inside the install folder, never the system's Python.
- A ready-built download (`.exe`, installer) cannot be read, so it cannot be checked. Say where it comes from and
  leave running it to the user.

**Record it**, so that it can be listed and removed: `sm.py record --name NAME --json FILE` with `kind` (plugin,
connector, program), `location`, `source`, `verdict` (`{"level", "summary"}`), `quarantine` (the checked copy),
`extra_paths`, `commands_run`, and `how_to_remove`. Then show the last screen:
`go say --file FILE` with `{"title": "Installed", "blocks": [{"type": "text", "text": "..."}]}`.

**Removing**: anything registered with Claude Code is undone with the command in `how_to_remove`, after the user
agrees. Then `go uninstall NAME` removes the folders and the record.
