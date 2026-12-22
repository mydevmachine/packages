---
name: use-devmachine
description: "Use when running, inspecting or troubleshooting the Devmachine CLI, or answering ANY question about a machine, workspace, server or VPS it manages, even a read-only one: what is published, DNS records, is my site or certificate working, installed packages, logins, tokens and secrets, RAM/disk/load, is the server healthy, connect to a workspace, run a command there, what is running in my workspaces, private access to a port, a changed host key, my server died, where is my config. Covers machines (including the local self:true one), workspaces, packages, sync, update, scheduled or recurring tasks (every day, weekly), expose, tunnel, dns, credentials, login, upload, download, Tailscale addresses, sessions, chats, the hub and its sentinels, trusted devices and pairing, delegates (one workspace working in another), Devmachine Remote, and any other devmachine subcommand. Not for writing a package's Ansible role (see create-devmachine-package) or changing the macOS app's boards (see edit-devmachine-boards)."
---

# Use Devmachine

## Machines: only through devmachine

- Create and change every machine with a devmachine command. A machine
  exists for devmachine only once it is in its configuration: check with
  `devmachine machines list`. Never create, provision or configure a machine
  by hand (`limactl`, `multipass`, raw `ssh`, editing `config.yml`) when a
  devmachine command does it. A machine made by hand is invisible to
  devmachine and to the app.
- A machine on this computer ("a local machine", "a Lima VM"):
  `devmachine machines create-local <name> --add --location local`. It
  needs Lima; if `limactl` is missing, install it with `brew install lima`. `--add` gives
  it the essentials (including `devmachine-app`); then run
  `devmachine sync --machine <name> --yes` to apply them.
- A server: run `devmachine machines scan --address <address>` and show the
  fingerprint to the person to compare with the provider's console. Then
  `devmachine machines add --address <address> --name <name> --fingerprint
  SHA256:… --location <location> [--key agent:SHA256:…] [--user <login>]`.
  Pass `--user` when the login is not root, as on every Mac.
- Before adding a machine, ask the person where it is, for example
  `hostinger`, `home` or `office`, and pass it as `--location`. With no
  answer, a server is `external` and a Lima VM made here is `local`. Change
  it later with `devmachine machines edit <name> --location <location>`.
- Your shell has no terminal, so a command that asks a question waits
  forever. Always pass the non-interactive flags, such as `--yes`, and
  `devmachine skills add --agent <agent> --yes`.
- Find the configuration with `devmachine config path`. Never guess it.

## Setting up a machine: the person decides

A machine runs Debian, Ubuntu, Arch Linux or macOS. A system built on one
of them, such as Linux Mint, Pop!_OS, Manjaro or EndeavourOS, is set up as
its base; nobody has tested it, and `setup` and `doctor` say so.

Some packages run only on Linux (`essentials`, `firewall`, `caddy`,
`docker`, `tailscale` and more): `devmachine --format json packages list`
shows each one's `platforms`, and `sync` refuses a package whose
`platforms` leave out the machine's system. Do not work around it: on a
Mac, `setup` and `machines add` start the machine with `base`,
`devmachine-app` and the package manager package instead of `essentials`,
and say so. Never pass `--no-essentials` for that.

- To set up a machine, use `devmachine setup` (a person at a terminal) or
  `devmachine machines add` (you). Never install Ansible, Homebrew or
  MacPorts yourself.
- When setup asks something — which package manager (Homebrew or
  MacPorts), or whether to install what the machine lacks — ask the person
  and wait for the answer. Never choose for them.
- Without a terminal, pass the person's answer as a flag:
  `--package-manager brew` or `--package-manager ports`, and
  `--install-prerequisites` only after they said yes to the install.
- `--yes` never means consent to install. Never use it, or
  `--install-prerequisites`, to get past a question the person has not
  answered.
- On a Mac already in the configuration, read
  `devmachine --format json doctor --machine <name>` before `setup` or
  `sync`. Each `prerequisite: <name>` entry of `checks[]` is something
  missing. Tell the person what is missing, and the steps only they can do:
  turn Remote Login on (System Settings > General > Sharing), give the admin
  login passwordless sudo, and allow full disk access for remote users when
  a package needs it.
- Before you compose a `devmachine run` command, read
  `devmachine --format json machines show <name>`. Use what is under
  `observed`: `pkg_mgr` (apt, pacman, homebrew, macports), `service_mgr`
  (systemd, launchd) and `path_prefix` (`run` already puts it first on
  `PATH`). `apt list --installed` on a Mac or
  `systemctl` on launchd is a guess, and it fails.

## First, always

Answer any question about a machine, workspace, DNS, published sites,
packages, logins, or configuration by running the matching `devmachine
<command>` below — never by reading or grepping the configuration folder or
an old Ansible repository by hand, even for a read-only question. This
applies whether the question is asked directly or comes up while doing
something else.

A command that contacts a machine (see Safety boundary) still needs the
person's explicit approval for that exact command. Ask for it — never fall
back to reading files instead.

## Question → command

| Question or need | Command |
| --- | --- |
| What's published / my sites / subdomains / Caddy routes | `devmachine expose list` |
| Publish a port as a site | `devmachine expose add <workspace> <port> --host <host>` (live in seconds, no sync needed) |
| DNS records / entries of a domain or zone | `devmachine dns list [zone]` |
| Does my domain/site work, certificate valid | `devmachine dns status [host]` |
| Add or change a DNS record | `devmachine dns add <name> <type> <value>` |
| Which DNS providers / zones are available | `devmachine dns providers` |
| Open / enter / connect to a workspace | `devmachine ssh [workspace]` or `devmachine mosh [workspace]` |
| Run a command on the server | `devmachine run "<command>"` |
| How much RAM / disk / load | `devmachine stats` |
| Is my server healthy / can it connect | `devmachine doctor` |
| What's installed / add a tool | `devmachine packages list` / `devmachine packages add <name>` then `devmachine sync` |
| Logins, tokens, API keys, credentials | `devmachine credentials list`, `devmachine login <credential>`, `devmachine secrets set <name>` then `devmachine credentials push` |
| My app's own secret / API key / `.env` value in a workspace | `devmachine secrets set <NAME> --workspace <workspace> [--env-file <path>] --push` |
| Send a file / screenshot / attachment to a workspace | `devmachine upload <file>... --workspace <workspace> [--dir <folder>]` (prints the path on the machine) |
| Get a file / folder from a workspace to this computer | `devmachine download <remote-path>... --workspace <workspace> [--to <folder>]` (default `~/Downloads`, never overwrites; a folder arrives as one `.tar.gz`) |
| Which address / IP will be used for a machine, Tailscale or Headscale addresses | `devmachine resolve [--machine <m>]`; join a private network with `devmachine login tailscale` (Headscale: set `tailscale.login_server` first) |
| Private access to a port (not a public site) | `devmachine tunnel <workspace> <port>` |
| Server fingerprint / host key changed | `devmachine machines trust [name] --check` (says what changed, changes nothing, and prints the `fix` and `verify` commands); after the person verifies the fingerprint on the server's console, run the printed fix (`--replace --expect <fingerprint>`) |
| Where is my config / what's in it | `devmachine config path` / `devmachine config show` |
| List machines / servers | `devmachine machines list` |
| List workspaces / accounts | `devmachine workspaces list` |
| SSH aliases for my terminal / aliases stale | `devmachine aliases` (check with `devmachine doctor`, fix with `devmachine aliases --write`) |
| What the macOS app shows: widgets, boards, the pages of Home | `devmachine widgets list`, `devmachine widgets pages` (the first page is `home`); to change one, use the `edit-devmachine-boards` skill |
| Which themes the macOS app can wear beyond its own three | `devmachine themes list`; check your own with `devmachine themes validate`, read the format with `devmachine themes schema` |
| Update everything / is devmachine up to date / upgrade | `devmachine update` (updates the CLI, packages pin and skills, runs doctor and `sync --check`, then asks before syncing) |
| Update only the CLI binary, nothing else | `devmachine update --cli-only` |
| Apply pending changes to the server | `devmachine sync` |
| What an update would change on the machines, before it does | `devmachine update --check` |
| Put back the hub and sentinel version a machine ran before | `devmachine update --rollback <machine>` |
| What is running in my workspaces / which agents are waiting | `devmachine sessions [--workspace <w>]` |
| Start, read, type into or end a session | `devmachine sessions new\|screen\|send\|keys\|kill <workspace> <name>` |
| Chats with a coding agent | `devmachine chat list`, `chat show <id>`, `chat send` |
| A server died, or I am moving to a new one | `devmachine machines replace <name> --address <new>`; read `references/when-a-machine-dies.md` first |
| A server where I only have one account, no administrator | `devmachine machines add --address <a> --name <n> --fingerprint <fp> --user <account> --access account`; `sync`, `expose add` without `--via`, machine packages and new workspaces are refused there, and commands run with `--workspace` |
| devmachine may now administer that machine / must stop | `devmachine machines elevate <name>` / `devmachine machines restrict <name>` |
| Which version of the CLI this is | `devmachine version` |
| Does this computer have what the CLI needs (ssh, mosh, a key) | `devmachine machine doctor` |
| What the CLI ran, and when | `devmachine logs path` prints the log's file |

The network (see [The hub and its sentinels](#the-hub-and-its-sentinels)):

| Question or need | Command |
| --- | --- |
| Is the hub up / which hubs are there | `devmachine hub status` |
| Which machines are online, and what version each runs | `devmachine hub get /v1/machines` |
| Put a hub on a machine / take it off | `devmachine hub deploy <machine>` / `devmachine hub undeploy <machine>` |
| Connect a machine to the hubs | `devmachine sentinel deploy <machine>` |
| Which devices are trusted | `devmachine auth list` |
| Trust this computer, or another one / stop trusting one | `devmachine auth join`, `devmachine auth add <name> --key <line>` / `devmachine auth rm <name>` |
| This computer's name, key, and which machine it is | `devmachine device show` |
| Bring a new or replacement computer into the network | `devmachine device join <repository> --none [--hub <url>] [--link <pair link>]`; read `references/a-new-or-replaced-computer.md` first |
| Let one workspace work in others | `devmachine workspaces delegate <workspace> --to <a>,<b> --can read\|sessions\|run`, and add `--yes` only once the person confirmed those workspaces and that level; with no arguments it lists them; `--remove` takes it away |
| Work in another workspace, from inside a delegate | `devmachine delegate list`, `delegate sessions`, `delegate run <workspace> "<command>"` |
| Keep addresses, logins and domains out of the repository | `devmachine config split` shows what would move; `--yes` moves it |
| Bring that private part to this computer, or send it | `devmachine config sync` |
| A second computer that answers over HTTP with a token | `devmachine remote status`, `remote allow\|deny`, `remote pair\|revoke` |
| Run a prompt or a command on a schedule in a workspace (daily, weekly, monthly…) | `devmachine scheduled add --workspace <w> --name <n> --folder <f> (--command <c> \| --harness claude --prompt <p> --permission-mode auto) --every <e> --at HH:MM --yes`; then `scheduled list`, `run <id>` to try it, `runs`/`log` to read it |

For a scheduled prompt, pick `--permission-mode auto`: nobody approves a tool
during a run, and `acceptEdits` refuses connectors such as Linear or email.
`--yes` on the first task in a workspace adds the `scheduled` package and syncs
its machine. Times are in the person's timezone; pass `--timezone` when it
differs from this computer's.

`widgets` and `themes` are local only: they never connect to a machine.
A theme comes from a package, the pinned release's or one in the
configuration folder with `themes:` in its `package.yml`; the person picks
it in the app, in Settings → Appearance → Theme. To write one, use the
`create-devmachine-package` skill.

## The hub and its sentinels

A **hub** is an always-on `devmachine` on one of the person's machines that
answers for all of them. A **sentinel** is a small service on a machine that
keeps a connection open to every hub, so the machine needs no open port. A
network may have several hubs, listed in `hub.yml`; each answers for
everything. It is optional: with no hub, everything goes over SSH.

- `ssh`, `mosh`, `setup` and `sync` still use SSH, never the hub.
- A hub reaches a machine with no sentinel over SSH with its own keys, which
  it usually lacks. Give each machine a sentinel.
- After a hub joins or leaves, run `sentinel deploy <machine>` again for every
  machine, and `workspaces delegate` again for every delegate.
- Upgrade hubs and sentinels with `devmachine update`, which does the hubs
  first and puts the old version back when one does not answer. Do not
  deploy them again by hand for that.
- A machine that cannot download a release takes the binary from this
  computer: `sentinel deploy <machine> --binary <path>`, built for that
  machine's system.
- A principal device can run commands in every workspace that has a sentinel.
  Never run `auth add`, `auth rm`, `pair approve` or `workspaces delegate`
  without the person's yes for that device or those workspaces.
- `sessions` is nearly as much as `run` for a delegate: typing into a shell
  runs commands. Offer `read` when looking is enough, and name a production
  workspace only when the person does.
- Pairing (`devmachine pair new`, `devmachine pair join`) needs a hub started with pairing on, which
  is off by default. Until then, use `auth join` or `auth add --key`.
- `config split` changes what the repository holds, not its history: what was
  committed before stays there. Every hub must be up and on a CLI that can
  hold the private part. Show the plan and wait for a yes before `--yes`.
- `auth registry init` prints a recovery key once and keeps it nowhere. Never
  run it yourself: the key would stay in your transcript. Tell the person to
  run it in their own terminal.

## How the pieces fit

Use the CLI as the source of truth. Do not replace a missing CLI operation with
ad-hoc SSH or an old Ansible repository without first identifying the missing
capability.

A **machine** is a server the CLI can reach, or the local computer itself when
marked `self: true` in `config.yml`. A **workspace** is an account on a
machine, Linux or macOS (never on a self machine). Each machine or workspace lists the
**packages** it has — an Ansible role plus `package.yml`, the CLI's only unit
of persistent state. `sync` is what converges a machine to match the
configuration; most other configuration edits, including `expose` (which
writes a route under the workspace, not a live proxy), only take effect once
`sync` runs. `run --package <name>` invokes a package's declared entrypoint
directly, without going through `sync`.

## Start here

Always begin with these local, read-only commands:

```bash
devmachine config path
devmachine help --json
```

Then run `devmachine <command> --help` for the selected operation.

## Reference

Read the matching file under `references/` before guessing at behavior:

| Question | File |
| --- | --- |
| Exact flags, subcommands, or command behavior | `references/commands.md` |
| A configuration key or setting | `references/settings.md` |
| An error message | `references/troubleshooting.md` |
| Machines, workspaces, `self` | `references/concepts/machines-and-workspaces.md` |
| Configuration file layout | `references/concepts/configuration.md` |
| Packages | `references/concepts/packages.md` |
| DNS and public sites | `references/concepts/dns.md` and `references/concepts/publishing.md` |
| Credentials | `references/concepts/credentials.md` |
| Agent skills shipped by a package | `references/concepts/agent-skills.md` |
| The hub, sentinels, several hubs, who may call | `references/network/hub-and-sentinels.md` |
| Moving to a hub, or bringing hubs and sentinels to a new version | `references/network/move-to-a-hub.md`, `references/network/upgrading-an-existing-network.md` |
| Trusted devices, `auth.yml`, pairing | `references/network/devices-and-auth.md`, `references/network/pair-a-device.md` |
| A workspace that works in others | `references/network/delegates.md` |
| The configuration's repository, `config split`, `config sync` | `references/network/versioning-your-configuration.md` |
| Devmachine Remote | `references/network/devmachine-remote.md` |
| Who trusts whom, what a stolen key gets | `references/security.md` |
| Replacing a dead machine | `references/when-a-machine-dies.md` |
| What a machine needs before setup, a Mac's prerequisites, consent | `references/what-a-machine-needs.md` |
| An app in the sidebar: a web page, a board or a views screen, `devmachine apps` | `references/app-format.md` |

These are copies of the CLI's own docs, kept in sync by
`scripts/sync-skill-references.sh`. When a copy disagrees with the installed
binary, the binary wins: prefer `devmachine <command> --help` and `devmachine
packages schema` for the running binary's own truth.

For anything the local references do not answer, read
https://mydevmachine.sh/llms-full.txt (every documentation page in
one file) or the page on https://mydevmachine.sh/.

## Safety boundary

- Configuration edits such as `packages add`, `workspaces edit`, and
  `workspaces defaults` are local until `sync`.
- Commands such as `doctor`, `run`, `stats`, `sessions`, `sync --check`,
  `update`, `hub`, `sentinel deploy`, `workspaces delegate`, DNS, and `expose`
  may contact a configured machine or a hub.
- A machine appearing in `config.yml` is not permission to contact it. Obtain
  explicit approval for the exact command before touching a real machine.
- Use a disposable local machine for development and acceptance. Reuse one
  fake machine for related checks.
- Public writes require the command's explicit consent boundary; for example,
  unattended `expose add` uses `--publish`, not `--yes`.

## Persistent versus volatile state

Leave deliberately volatile software unmanaged. For state that must converge,
reuse a published package or create a local package; do not silently install it
with `run`. Use `run` to invoke a package entrypoint or for an explicitly
temporary operation.

## Before reporting completion

Run the command's dry-run mode when available, inspect the target named by the
effective configuration, apply only with the required approval, and verify the
result through a Devmachine command.
