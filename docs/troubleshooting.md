# Troubleshooting

Find the symptom, then the fix. If yours is not here, see the [FAQ](faq.md) or
[open an issue](https://github.com/gigantem/pir-bar-raiser/issues) with what you ran, what you
expected, and the exact message.

- [Python](#python)
- [VS Code](#vs-code)
- [Antigravity](#antigravity)
- [What the tools tell you](#what-the-tools-tell-you)
- [The rendered document](#the-rendered-document)

## Python

**The agent stops with "run `python -P -m pip install -r …/requirements.txt`".**
The prerequisite check (`python -P -c "import yaml, jsonschema, docx"`) failed in the agent's terminal.
Run the command it gives you, in the same environment the agent uses (see
[Install, step 2](install.md#2-python-and-its-packages)). The agents stop here on purpose rather than
working around it.

**`python` says "Python was not found" (Windows).**
That is Windows' Microsoft Store placeholder. Install Python 3.12 or later
(`winget install --id Python.Python.3.12 -e`) and open a new terminal. If it persists, turn off the
`python` entries under **Settings › Apps › Advanced app settings › App execution aliases**.

**`pip` says "Could not open requirements file" and the path starts with `%USERPROFILE%`.**
PowerShell, VS Code's default terminal on Windows, does not expand `%USERPROFILE%`; that is cmd's
form. In PowerShell use `$env:USERPROFILE` instead
([Install, step 2](install.md#2-python-and-its-packages) gives the whole path).

**`python --version` prints something below 3.12 (Windows).**
Another Python comes first on your `PATH`. `py -0` lists the versions installed; make a virtual
environment with 3.12 and activate it in the terminal the agents use
([Install, step 2](install.md#2-python-and-its-packages) shows how).

**`python --version` prints Python 2.7, or something below 3.12 (Linux, macOS, WSL).**
Your system's `python` is an older interpreter. Create a virtual environment with a newer one and
activate it in every terminal (the [Install](install.md#2-python-and-its-packages) guide shows how);
inside it, `python` is the right version. The tools themselves stop with "requires Python 3.12 or
later" when run by an older one.

**Python says "Unknown option: -P".**
That Python is older than 3.11, so it is below the 3.12 the tools need. Install a newer one, or use a
virtual environment made with one (see the next entries and
[Install, step 2](install.md#2-python-and-its-packages)). Do not drop the `-P`: it is what stops a file
in the workspace from running in place of a package.

**`python3 -P -m venv` fails with "ensurepip is not available" (Debian, Ubuntu).**
Install the venv module for your Python first, for example `sudo apt install python3-venv` (or
`python3.12-venv`), then create the environment again.

**A tool stops with `ModuleNotFoundError: No module named 'yaml'` (or `'jsonschema'`, or `'docx'`).**
The Python that ran the tool does not have the three packages. This is a traceback from Python, not
one of the gate's findings. Install the packages into the Python you run the tools with
([Install, step 2](install.md#2-python-and-its-packages)); their names on PyPI are `PyYAML`,
`jsonschema` and `python-docx`, so `docx` comes from `python-docx`.

**`pip install` fails, or says "externally-managed-environment".**
Your system Python does not let pip install into it. Use a virtual environment as above and run the
install inside it.

**It worked in one terminal but not in the editor.**
The editor's terminal may start a different shell or not activate your environment. Open a new
terminal in the editor and run `python --version` and `python -P -c "import yaml, jsonschema, docx"`
there; add the activation line to your shell's startup file if needed.

## VS Code

**`/assess-pir` does not appear in Copilot Chat.**

- This release has not yet been run in a live VS Code with Copilot Chat, so the cause may be ours.
  Go through the checks below, and if none helps, [open an
  issue](https://github.com/gigantem/pir-bar-raiser/issues) with your VS Code and Copilot Chat versions.
- Check the extension is installed: `code --list-extensions --show-versions` lists
  `gigantem.pir-assessor`.
- Check VS Code is 1.109 or later (**Help › About**) and GitHub Copilot Chat is installed and signed
  in, with agent mode available.
- Reload the window (**Developer: Reload Window**) after installing.
- **Connected to WSL, SSH or a container?** The extension must be installed on that side. Install it
  from the connected window itself ([Install, 3a](install.md#3a-vs-code-with-github-copilot)).

**The agent asks where the skill folder is, or says it cannot find a tool.**
Give it the folder that holds `SKILL.md`; [Install](install.md#2-python-and-its-packages) lists the
path for each setup. In a POSIX shell,
`ls -d ~/.vscode*/extensions/gigantem.pir-assessor-*/skills/pir-assessment` prints it.

**VS Code says the version is already installed.**
Reinstall with `code --install-extension pir-assessor-<version>.vsix --force`.

**Two copies of the agents appear.**
An older copy of the extension, installed under a different name, is still present. Remove the one
you do not want from the Extensions view.

## Antigravity

**The plugin does not load.**

- The folder must be `…/plugins/pir-assessor/`, with `plugin.json` directly inside it. Unpacking the
  archive *into* an existing `pir-assessor` folder gives `pir-assessor/pir-assessor/`, which does not
  load: delete the folder and unpack into the plugins directory itself.
- Restart Antigravity after installing or replacing the plugin.
- For the CLI, install the unpacked folder with `agy plugin install`; the CLI does not read the App's
  plugins directory.

**No `/assess-pir` slash command.**
Antigravity documents skills as slash commands in the App and the CLI; its documentation does not say
whether the IDE offers them. Ask for the workflow by name instead: "assess this PIR", "interview the
owner for pirs/<stem>.yaml, round 1", "review pirs/<stem>.yaml at the go stage".

**Old files are still there after an upgrade.**
Unpacking over an old folder keeps files the new release removed. Delete the `pir-assessor` folder
first, then unpack.

## What the tools tell you

**A validator "fails" with a list of findings (exit 1).**
That is the result, not a broken tool: the findings are the gaps. Exit 2 is different: the tool could
not run, because of a wrong argument or a file that cannot be opened ("cannot be opened, so nothing
was validated"), most often a mistyped path. See
[Usage: what the results mean](usage.md#what-the-results-mean).

**"… a fault in the validator, not a gap in the artifact" (exit 2).**
The validator itself failed part-way through that file, so its findings are incomplete and none of
them should be acted on. The other files in the same run are still validated. This is a bug in the
tool: [open an issue](https://github.com/gigantem/pir-bar-raiser/issues) with the message and the
shape of the value it stopped at, never the PIR itself.

**A finding on text that looks right (`PIR-OWNER-PLACEHOLDER`, `PIR-BLAME-LANGUAGE`).**
The validators read text the way a reader sees it: invisible characters (a zero-width space, a
direction mark) are dropped, accents on Latin, Greek and Cyrillic letters are dropped, and a
Cyrillic or Greek letter that looks Latin is read as Latin when it sits in a word with Latin
letters. A value pasted from a chat or a document can carry them, so an owner that shows as
"Product owner" or "TBD" is read as exactly that. Retype the value. A real name with accents is
not affected: "José" is read as "Jose", which no list holds. Words wholly in another alphabet keep
their letters, and so do marks in scripts such as Devanagari or Thai.

**"REFUSING TO WRITE … reviews/ holds attestations a reviewer signed".**
The review scaffold is not a review, so the tool will not write it anywhere a review could be
mistaken for one: inside a directory called `reviews`, through a symbolic link, or under a review's
file name. Write it elsewhere (for example `<stem>.scaffold.json` at the workspace root) and let the
reviewer write the review.

**`REVIEW-PASS-UNVERIFIED`: "the packet has changed since it was reviewed".**
A passing review records the exact packet it reviewed. The packet has changed since, so the pass no
longer counts. Review the packet as it is now (`/review-pir` again).

**`REVIEW-STAGE-AHEAD`.**
The review claims a stage the PIR has not reached, such as a `go` review of a packet still in
`draft`. Move the packet's `status` on when it really is in that review, or review at an earlier
stage.

**`REVIEW-WARNING-UNADDRESSED`.**
The review passes, but the gate warns on the packet and the review says nothing about that rule.
Add a finding whose `rule` is the warned rule, or name the rule in the section's `coverage` entry
with what you made of it.

**`REVIEW-WAIVER-PARTY`.**
A waiver is accepted by `pir-reviewer`. The reviewer finds the risk; the person or team who accepts
it is named in `waiver.by`, such as the GO forum or the product owner.

**`REVIEW-PLACEHOLDER-TEXT`.**
A "TBD", "???", "TODO" or `HUMAN_CONFIRM` is left in the review's own words (the summary, a coverage
entry, a rationale, a fix, a question, a note, a waiver's reason or a check's basis). Finish the
judgement, or record `FAIL` until it is formed. A finding's `evidence` may quote the packet's own
placeholder; a basis does not, so write "the placeholder owner" rather than quoting it.

**`REVIEW-CHECK-MISSING` or `REVIEW-CHECK-UNKNOWN`.**
The review's `checks` block does not match the packet's items: a judgement was dropped, one was
added for an item the packet does not have, or an item is judged as the wrong kind. The scaffold
renders exactly one entry per item with its kind; start from a fresh scaffold of the packet as it is
now and carry your judgements across. The set is compared only while the review is of the packet's
current bytes: a `FAIL` review of a packet that has since changed is history and its set is not
compared; a pass of changed bytes is already refused as unverified.

**`REVIEW-CHECK-BASIS`.**
A check's basis is "Looks good", "No issues found" or another whole-value stock phrase (a very
short one, such as "OK", also fails the schema's minimum length). Say what in the packet or its
sources shows the verdict: which clause, which figure, which owner agreed.

**`REVIEW-CHECK-UNFOUND`.**
An item is judged `not_met` but no finding targets it, so the shortfall has no required fix. Record
the finding (its `target` is the item's id, its path, or a path inside it such as
`$.customer_impact.how_many` or `$.action_items[0].owner`), or judge the item `met` and say on what
basis. A path on an id-keyed item is matched only while the review is of the packet's current bytes.

**`REVIEW-CHECK-CONTRADICTED`.**
An item is judged `met` while a blocker finding targets it. A met item cannot block: judge it
`not_met`, or lower the finding's severity if it does not block.

**`LEDGER-…` findings about questions or pointers.**
The ledger is held to the interview it came from (same questions, word for word) and to the packet
(every `applied_to` pointer must name something that exists). If you edited the packet by hand and
removed a value an answer had put there, the ledger reports it.

**`LEDGER-RESOLVED-STILL-FAILING`.**
The ledger says `RESOLVED`, but the packet it names still fails the rule an answered question was
about. Either the answer never reached the packet (apply it, then validate the packet), or `scope.packet`
names the wrong file, or the question cannot be closed yet: record it as `deferred` with an owner
and a date, or `waived` with a reason, and the ledger will no longer claim it was answered.

**`LEDGER-APPLIED-CONTAINER` and `LEDGER-APPLIED-ELSEWHERE` (warnings).**
An `applied_to` pointer should name the field or the entry the answer changed, such as
`/key_timings/time_to_detect_minutes` or `/timeline/5`, not a whole section such as `/timeline`, and
at least one pointer should be in the section the question was about.

**`check_artifact_conventions.py` says SKIP.**
Nothing is filed under `interviews/`, `clarifications/` or `reviews/` yet. A skip is not a pass; it
means there was nothing to check.

**"… leaves the repository root, so it is not opened", "an artifact may be at most 1048576 bytes",
"… nests more than 64 levels deep", "YAML aliases … are not accepted", "YAML merge keys (<<) are not
accepted" or "the key … appears twice".**
The tools read every artifact as someone else's input: a cited path must stay inside the workspace
(run the tools from its root), a file over 1 MiB is refused unread, one nested more than 64 levels
deep is refused, and so are YAML aliases (`*name`) and merge keys (`<<:`). A key written twice in one
mapping is refused too: a person reading from the top sees the first value and a YAML reader keeps
the last, so the two would be reading different PIRs. Write each key once, where it belongs. Keep
cited files inside the workspace, or mark evidence that lives elsewhere as `external:`.

## The rendered document

**The table of contents is empty.**
The editor fills it on request. In Word, right-click it and choose **Update Field**, or press F9; in
LibreOffice, **Tools › Update › Update All**.

**Sections say "not yet provided".**
The packet has no content for them yet. The renderer never fills a gap; close it through the
interview and render again.

**The graphs are missing.**
Figures render as captions with their source; the graphs themselves live where the packet says, and
are pasted in by the PIR owner.
