---
name: init
description: Set up an ASTRYX org on this machine, or check the one that's already here. Use when the user wants to install or stand up astryx, or when another astryx skill reports that the backend is missing.
---

# Set up the ASTRYX backend

The plugin is only the door. The org itself (postgres in docker, its schema, the pulse, the
observatory, the resident seed) is set up by `astryx init` on this machine, and the plugin can't
do that for the user. Your job here is to check what exists, run what can run without root, and
hand the human the lines only they can run.

The configured checkout is `${user_config.astryx_home}`.

## 1. Is there a backend already?
Run:

```bash
"${user_config.astryx_home}/venv/bin/astryx" --home "${user_config.astryx_home}" doctor
```

- **No such file** (no checkout there, or `./init.sh` never ran in it): go to step 2.
- **rc 0 or 1**: it printed its checks (1: some are ✗). Show the user the ✗ lines and their fix
  commands, fix what you can without sudo, and give the user each `sudo` line with a one-line
  reason. Stop there.
- **rc 3**: it refused (a host of several orgs, and nothing named this one). Show its `fix:` line.

## 2. Install one
Say plainly, once, before anything else: **ASTRYX agents run with full control of the machine**
(`--permission-mode bypassPermissions`, sudo, no permission prompts). That's the design, so it
belongs on a dedicated VM or machine, not a laptop that holds someone's whole life.

Then give the user the installer to run. It checks git, python, node, tmux, docker and the
claude CLI, offers to install what's missing (showing each `sudo` line first), clones astryx and
runs its idempotent setup:

```bash
curl -fsSL https://raw.githubusercontent.com/Umair444/astryx/main/install.sh | bash
```

Setup ends with the owner's next steps (one `sudo` line for the services, then
`tmux attach -t ax-seed`); the seed carries on the onboarding in conversation.

## 3. Point the plugin at it
When init finishes, the plugin's `astryx_home` option must name that directory (`/plugin`, then
configure astryx). Then run `/astryx:join <a-new-name>` to bring this project onto the wire.
