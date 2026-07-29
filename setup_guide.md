# Study Environment Setup
## Hermes Agent on native Windows, configured for forensic timeline reconstruction

Follow this in order. Each step says what it does and why the study needs it.

Sources: the Hermes README at github.com/NousResearch/hermes-agent, the official configuration documentation at hermes-agent.nousresearch.com/docs/user-guide/configuration, and source read at commit `fb8d824bcb7523808b6599425e0545eecc3d0190`. Items not confirmed in those places are labelled unverified.

---

## Before you start

You need three things.

An API key you are willing to throw away. Configuration files inside the captured directory hold credentials, and those get committed into the local git history where they persist after deletion. Use a key created for this study and rotate it when the study ends. Do not use a key tied to anything else.

Free disk space. Exact requirements are unknown until the first capture is measured. Have several gigabytes free to start, and plan for an external drive for the archive before the main collection.

A full backup of your machine, taken before you start. Not because this tooling is dangerous, but because you are about to run an autonomous agent with shell access for weeks. The official documentation states plainly that the agent has the same filesystem access as your user account.

---

## Step 1: Install

Open PowerShell and run the installer from the README:

```
iex (irm https://hermes-agent.nousresearch.com/install.ps1)
```

The README states this installs uv, Python 3.11, Node.js, ripgrep, ffmpeg, and a portable MinGit unpacked to `%LOCALAPPDATA%\hermes\git`, without requiring admin rights. If Git is already installed it uses that instead.

Native Windows install lives under `%LOCALAPPDATA%\hermes`. Do not use the WSL2 path. A WSL2 install puts the agent's home inside a Linux virtual disk, which would make this a Linux artifact study wearing a Windows label.

If your antivirus quarantines `uv.exe` from the Hermes `bin` folder, the README documents this as a known false positive and gives an attestation-based verification procedure plus whitelisting instructions. Whitelist the folder, not the file hash, since Hermes updates `uv` and the hash changes.

---

## Step 2: First run and model configuration

```
hermes setup
```

runs the full setup wizard. Alternatively `hermes model` configures the provider and model on its own.

The configuration documentation notes that on a brand-new install the bundled default config has `model` set to an empty string sentinel, and that running `hermes setup` or `hermes model` upgrades that key in place to a mapping with provider, default, base URL, and API mode sub-keys.

Then confirm the installation is healthy:

```
hermes doctor
```

---

## Step 3: Record the exact version before touching anything else

This is provenance, and it must be captured before the environment drifts.

```
hermes config
```

Record the agent version, the model identifier, and the provider. Also record the release tag you installed. The current release at the time of writing is v0.19.0, tagged v2026.7.20, released 20 July 2026. Twenty-two releases exist, so this project moves fast enough that an unrecorded version is a real threat to reproducibility.

---

## Step 4: Study configuration

Each setting below has a reason. All are set with `hermes config set KEY VALUE`, which the documentation states routes API keys to `.env` and everything else to `config.yaml`.

### Pin the terminal backend to local

```
hermes config set terminal.backend local
```

The documentation lists six backends and describes `local` as the default, running commands directly on your machine with no isolation and no special setup. Docker on Windows would pull WSL2 into a study we have declared native. Fixing the backend also keeps it from becoming an uncontrolled variable.

### Turn off pre-update backups

```
hermes config set updates.pre_update_backup off
```

The documentation describes `pre_update_backup` as the single pre-update safety knob, with `quick` as the default snapshotting critical state files into `state-snapshots/`, and `full` additionally zipping the entire Hermes home into `backups/`. Both write large artifacts into the directory we are capturing, which would pollute every diff. We take our own captures, so this backup is redundant and harmful to the experiment.

Do not run `hermes update` during the study at all. A version change mid-collection invalidates the corpus.

### Enable timestamps in the transcript

```
hermes config set display.timestamps true
```

The documentation describes this as prefixing user and assistant labels with times in the CLI and TUI transcript. This is a second, independent clock reading alongside the harness clock and the database timestamp column, and multiple clocks per event is one of the things that breaks naive timelines.

### Leave the write-approval gates OFF

The documentation describes `memory.write_approval` and `skills.write_approval`, which stage agent writes for manual approval, and `skills.guard_agent_created`, a content scanner that is off by default.

Leave all three at their defaults for the collection. They are appealing as safety controls, but each one changes when and whether writes land on disk, which is precisely the behavior under study. Turning them on would mean measuring the approval mechanism instead of the agent.

If you want them on while you are learning the tool before collection begins, that is fine. Turn them off before the idle baseline, and treat anything captured with them on as practice data, not study data.

### Note the compaction threshold, do not change it yet

The documentation gives compression defaults including `enabled: true`, `threshold: 0.50` of the context limit, `protect_last_n: 20`, and `protect_first_n: 3`.

The compaction scenario will need this lowered so a session triggers compaction without an enormous transcript, but the default must be recorded first and the change made deliberately as a scenario parameter, not quietly during setup.

---

## Step 5: Containment

Two controls worth applying, both from the official documentation.

The documentation describes `HERMES_WRITE_SAFE_ROOT` as an environment variable that confines agent file writes, and shows the file-mutation verifier reporting writes denied for being outside it. Setting this to your study working directory limits the blast radius of an agent that decides to write somewhere unexpected. Confirm the exact behavior yourself before relying on it; I have seen it referenced in the documentation but have not read its implementation.

The `hermes tools` command configures which tools are enabled, and `agent.disabled_toolsets` in `config.yaml` suppresses toolsets globally across the CLI and every gateway platform. Disabling toolsets you do not need reduces both risk and diff noise. Record whatever you disable, because it changes which activities are possible and therefore what the scenario set can cover.

Run Hermes from a dedicated working directory containing nothing of yours. The documentation notes that the CLI always uses the launch directory as its working directory.

---

## Step 6: Create a session so the databases exist

Start the agent and send at least one message:

```
hermes
```

Type anything, wait for a reply, and leave it running. This creates the session store. Without it there is nothing to acquire.

---

## Step 7: Run the acquisition test

With Hermes still running and holding its files open, in a separate terminal:

```
python acquisition_test.py
```

This is read-only. It never opens the databases with SQLite, because closing a SQLite connection triggers the `TRUNCATE` checkpoint confirmed in source, which folds the write-ahead log into the main database and destroys the frame history we need as evidence.

Send me the console output and the JSON file it writes. It decides whether the harness acquires files by plain copy or needs Volume Shadow Copy, and the harness cannot be finished without that answer.

---

## What to expect on disk

The official configuration documentation gives this layout, using the Unix home path. The native Windows equivalent under `%LOCALAPPDATA%\hermes` is expected to match but is unverified until you confirm it.

```
config.yaml     settings
.env            API keys and secrets
auth.json       OAuth provider credentials
SOUL.md         primary agent identity
memories/       persistent memory: MEMORY.md, USER.md
skills/         agent-created skills
cron/           scheduled jobs
sessions/       gateway sessions
logs/           logs, secrets auto-redacted
```

Plus `state.db` and, per source, a second database `kanban.db`, with `-wal` and `-shm` side files when write-ahead logging is active.

This layout settles a question that was open in the brief. Memory and skills are files, not database rows. The git file layer therefore carries memory, skills, persona, configuration, and logs with line-level diffs, and the database layer carries the conversation record. Both are load-bearing, and every capture must be atomic across the two.

One consequence worth noting early: the documentation gives `memory.memory_char_limit` a default of 2200 characters and `memory.user_char_limit` a default of 1375. Bounded memory files mean memory is not append-only. Older content is presumably rewritten or dropped as the limit is approached, which makes memory a mutating record and puts it squarely inside the timeline problem rather than beside it. How that trimming behaves is unverified and is now on the reading list.

---

## Not yet verified

How to disable the cron scheduler for attribution scenarios. Scheduled jobs produce filesystem changes with no user activity, which a naive difference function misattributes. The `cron/` directory exists and `hermes cron edit` is referenced in the documentation, but the disable mechanism has not been confirmed.

The exact behavior and scope of `HERMES_WRITE_SAFE_ROOT`.

Whether the native Windows directory layout matches the documented Unix layout.

Whether the security documentation's command approval mechanism is suitable during collection or whether it distorts artifacts the way the write-approval gates would.
