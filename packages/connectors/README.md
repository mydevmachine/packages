# connectors

One place for the accounts your agents use.

It holds your integrations on one machine of your tailnet: MCP servers, and
APIs described by an OpenAPI document. You sign in to each one once. Then you
make **groups** of them, such as `work`, `personal` or one per agent. Each
group has an MCP address and keys of its own, so every agent, on any machine,
uses the same accounts without connecting each one again, and none reaches
more than its group.

```
devmachine packages add connectors --machine <machine>
devmachine sync --machine <machine>
devmachine secrets set connectors          # the admin token: any long random text
devmachine credentials push
devmachine connectors doctor
```

Then, from the CLI or from the Connectors place in the app. The app draws
that place itself, from `apps/connectors/app.yml`: every list and button runs
a command of this package on the machine, so the app needs no address and no
sign-in of its own.

```
devmachine connectors add linear
devmachine connectors connect linear
devmachine connectors groups create work
devmachine connectors groups add work linear
devmachine connectors keys create work --label laptop
```

For one MCP address with everything, make the group with `--all` instead:

```
devmachine connectors groups create everything --all
devmachine connectors keys create everything --label laptop
```

It holds every connection, with every tool that is turned on, and takes each
new connection by itself. `groups add` and `groups remove` are refused on it;
`groups edit everything --no-all` turns it back into a group you fill. No
such group is made at install: an address that opens every account you will
ever connect is something you ask for.

`keys create` prints the key once, with the command that adds the group to
Claude Code. `devmachine connectors mcp-config work` prints the same for Codex
and for any client that reads an `mcpServers` JSON.

`devmachine connectors browse` lists every connector in one place: what you
added, then what the catalog still offers, each with its state and the one
thing to do next. It is the `GET /api/v1/browse` route, the one read a screen
needs to draw the list.

## One group on the internet

A group's address answers inside your tailnet. A client that runs somewhere
else cannot reach it, and Claude's own connectors (claude.ai, desktop,
mobile) run in Anthropic's cloud. For those, a group can be published, one
at a time:

```
devmachine machines edit <machine> --set connectors.public_host=connectors.example.com
devmachine dns add connectors.example.com A <the machine's public address>
devmachine sync --machine <machine>
devmachine connectors groups publish work
devmachine connectors mcp-config work --client claude
```

- **Off until you ask, group by group.** With no `public_host` nothing is on
  the internet. With one, still nothing is, until a group is published.
  `groups unpublish` takes it away at once and ends every sign-in approved
  for it; the tailnet address and the group's keys go on working.
- **Only that group's own paths answer.** A second port serves the public
  host, and it knows three things per published group: `/g/<group>/mcp`,
  the sign-in under `/g/<group>/oauth/`, and the two documents that
  describe it. Every other path is one and the same 404: another group,
  a group that does not exist, the API, the screen, and the engine, whose
  open sign-up never reaches the internet. A test asks for each of them.
- **Caddy forwards only the shape of those paths**, from a site file this
  package writes in `/etc/caddy/sites.d`, so the machine needs the `caddy`
  package. Which groups are published is decided by the port behind it,
  because that changes without a sync and Caddy's file cannot.
- **A key of the group opens it**, as on the tailnet: Claude Code and the
  API send `Authorization: Bearer <key>`.
- **Claude signs in.** Its connectors cannot send a key, so each published
  group is an OAuth 2.1 authorization server of its own, at
  `https://<host>/g/<group>/oauth`, with dynamic client registration and
  PKCE, as the MCP authorization spec asks. Claude opens a page that asks
  for a key of the group. Approving mints a key for that client alone and
  hands Claude tokens that stand for it. So the client shows in the group's
  keys under its own name and is revoked like a key. Tokens are kept as
  hashes; the page and the token endpoint are rate limited.

## It needs Tailscale

Nothing here listens on a public address. The service answers on loopback,
and `tailscale serve` publishes it over HTTPS inside your tailnet, on the
machine's own `ts.net` name and certificate. So:

- The machine needs the `tailscale` package and has to have joined your
  tailnet (`devmachine login tailscale`). The package declares that need, and
  a sync **stops before installing anything** when Tailscale is missing, not
  logged in, or your tailnet has HTTPS certificates turned off, and says
  which. A dry run warns instead.
- Every client has to be in the tailnet too: the agent that calls a group's
  MCP address, and the browser you sign in to a service with. A provider sends
  that browser back to `https://<machine>.<tailnet>.ts.net:7480/oauth/callback`,
  which only a device in the tailnet reaches.
- Turn on MagicDNS and HTTPS Certificates in the Tailscale admin console,
  under DNS. A sign-in redirect needs HTTPS, and providers refuse plain HTTP
  on anything but loopback.

## What a sync does

- Makes the account `devmachine-connectors`, which runs everything here.
- Installs Node.js 20 from its release, checked against its checksums, under
  `/opt/devmachine-connectors`, for the engine alone.
- Builds the engine, [comind-mcp](https://github.com/comind-pro/comind-mcp)
  (MIT), from a pinned commit: its image is not public. One small patch is
  applied first, kept in `files/patches/`. The engine builds its sign-in
  redirect from the address it listens on, which no provider accepts; the
  patch makes it use the published address. A commit the patch does not fit
  fails the sync instead of running an engine whose sign-ins cannot work.
- Makes the engine's own secrets once, in `/etc/devmachine-connectors/engine.env`,
  readable by root only. A later sync never replaces them: they are what the
  stored accounts are encrypted with.
- Installs the Connectors API, a small Python service with no dependency
  beyond Python 3, with the catalog and the screen it serves.
- Keeps both running: systemd units on Linux, launch daemons on macOS. The
  engine listens on loopback and is never published.
- Publishes the Connectors API with `tailscale serve --https=7480`.

It runs on Linux and on macOS, with the same paths, the same ports and the
same commands.

### On a Mac

- Node.js comes from the same pinned release, for `darwin` on arm64 or x64.
  Nothing is installed from Homebrew or MacPorts, so it does not matter which
  one the Mac uses. `git` comes with the command line tools, which the Mac
  already needed to be set up at all.
- The account is a hidden system account, kept off the login window.
- The services are three launch daemons in `/Library/LaunchDaemons`:
  `devmachine.connectors.engine`, `devmachine.connectors` and
  `devmachine.connectors.token`. They start at boot with nobody logged in.
- launchd cannot read a service's secrets from a file, and those files are
  root's alone. So each daemon starts `launch/launch` as root, which reads
  them into the environment, gives up root for the service's own account and
  becomes the service. The token daemon watches the admin token's file and
  restarts the API when `credentials push` writes a new one.
- The services run on `/usr/bin/python3`, the system's own, because launchd
  has no `PATH` and a Homebrew or MacPorts python moves with every upgrade.
- Logs are `/var/log/devmachine-connectors.log` and
  `/var/log/devmachine-connectors-engine.log`. On Linux they are in the
  journal: `journalctl -u devmachine-connectors -u devmachine-connectors-engine`.
- A Mac's admin login is not root. The CLI runs the package's commands
  through `sudo -n`, as it does for every machine package, so that login
  needs passwordless sudo, which a Mac set up by Devmachine already has.
- A Mac that sleeps takes the group addresses down with it. Keep it awake.
- If Tailscale on the Mac is the App Store app, the `tailscale` command has
  to be on the `PATH` (`/usr/local/bin`, Homebrew's or MacPorts' `bin`), or
  the sync stops and says Tailscale is missing.

## The pieces

```
agent ── https, tailnet ──> tailscale serve ──> Connectors API (127.0.0.1:7480)
                                                  ├─ /api/v1/…      the API: admin token or a signed-in screen
                                                  ├─ /              the screen
                                                  ├─ /g/<group>/mcp a group's MCP endpoint: a key of that group
                                                  └─ /oauth/callback where a provider sends the browser back
                                                        │
                                                        v
                                                  engine (127.0.0.1:7481, never published)
```

The package is the API. The CLI and the screen talk to the Connectors API and
nothing else; only `connectors_api/comind.py` knows the engine's own routes,
behind the interface in `connectors_api/engine.py`. Replacing the engine means
writing that one file again.

## Who may do what

- **The admin API** takes the admin token, as `Authorization: Bearer <token>`.
  Being in the tailnet is not enough. The token is the package's credential:
  `devmachine secrets set connectors` keeps it in your keychain and
  `devmachine credentials push` delivers it to `/etc/devmachine/connectors/env`.
  The service picks up a new one by itself. Without a token the API refuses
  every call and says how to deliver one.
- **The app's screen** runs the package's commands over the CLI's own
  connection, like the CLI. It has no sign-in.
- **The web page**, the same screen for a browser or a phone in your tailnet,
  signs in with a code from `devmachine connectors open`, which works once
  and for five minutes. The browser then holds a session for 30 days. The
  token itself is never typed into a page.
- **A group's MCP endpoint** takes a key of that group. A key opens one group
  and nothing else, and the admin token does not open any.
- **The CLI** reaches the machine over SSH, as `devmachine run` does, and
  calls the API on the machine itself. So it works from a computer that is
  not in the tailnet, and the token never leaves the machine.

One limit to know: the engine answers any account on the machine itself, on
loopback, and lets it sign up for an engine account of its own. Such an
account sees none of your connections, and the Connectors API gives its
groups no address. Still, put this package on a machine whose local accounts
you trust.

No secret comes back out. A header value, a client secret or a token you
store is kept encrypted by the engine and no command or API call returns it.
A key is shown once, when it is made; after that only its first characters
are listed.

## The catalog

`files/service/catalog/` holds one JSON file per service: where it answers,
how it signs in, and what it needs from you first. Every entry was checked
against the live service: the address answers, and for a service that signs
in through a browser, its sign-in accepts a redirect to a tailnet HTTPS
address.

Three kinds of entry:

- **Sign in and go**, for example Linear, Notion, Sentry, Atlassian, Stripe,
  Cloudflare, Supabase: `connectors add <id>`, then `connectors connect <id>`.
- **Your own app first**: Slack, Asana, Google Calendar and Google
  Drive only answer an OAuth client you created. `connectors setup show <id>`
  says where to create it and gives the exact redirect URL to register;
  `connectors setup set` stores the client id and secret.
- **A token**: GitHub and Render take a token you make in their settings.

Anything else is a connection of your own:

```
devmachine connectors add --name notes --mcp https://mcp.example.com/mcp --oauth
devmachine connectors add --name billing --openapi https://api.example.com/openapi.json --header Authorization
```

`--header Name` asks for the value without echoing it.

Some well-known services are left out on purpose, because their sign-in only
accepts clients they know: Figma, Vercel, Intercom, Square and CircleCI refuse
a redirect to a tailnet address. Add them as your own connection with a token
in a header where the service offers one.

### The registry

54 is what this project checked by hand, and it is not everything. So the
service also reads the public registry at [integrations.sh](https://integrations.sh):
about 3,400 more MCP servers and APIs after the duplicates are taken out.
Nobody here checked them. They are marked `registry` in every list, and the
verified ones come first.

- **It is fetched, never shipped.** The service reads
  `https://integrations.sh/api.json` when it starts and its copy is older
  than a day, and daily after that. The copy is
  `/var/lib/devmachine-connectors/registry.json`. A machine that is offline,
  or a site that is down, changes nothing: the last good copy stays, and
  with no copy the list is the verified catalog alone. A sync never waits on
  it and cannot fail because of it. `devmachine connectors registry refresh`
  reads it now.
- **It is somebody else's text.** A download over 16 MB, one that is not the
  registry's shape, or one with fewer than 100 usable records is refused
  whole. From each record only a few fields are kept, cut to length. An
  address has to be `https://` with no login in it. Nothing in it is ever
  run or put into a command line. The same holds for an API's own
  description, read when you add one: only https addresses and plain header
  names are taken from it.
- **One row per service.** A verified entry wins over a registry record with
  the same address, the same host or the same name. Inside the registry, the
  same address twice keeps the curated record, then the more used one. A
  service with an MCP server and an API is one row, the MCP server; its
  setup says the API exists.
- **MCP servers and OpenAPI descriptions in JSON are taken.** CLIs are not
  connectors. GraphQL is left out because the engine has no GraphQL source.
  A description in YAML is left out because the engine reads JSON.
- **How one signs in is found out when you add it**, since most records do
  not say. A server is tried without a login, then with the sign-in MCP
  servers offer by themselves. When the provider refuses a client it does
  not know, the connection asks for a client id of your own and shows the
  redirect URL to register. An API that signs in (every Google API, for
  one) always needs your own OAuth client, with its id and its secret.

The list is read a page at a time. The screen's `connectors` command takes
`--search=`, `--show=` (installed, verified, registry or custom), `--page=`
and `--limit=`, the service narrows and cuts the list, and only the page
travels: about 30 KB for 50 rows, not the whole list. A button on a row
answers with that one row, so nothing is read again.

`connectors.registry: false` turns the registry off: nothing is fetched and
the list is the verified catalog.

The registry's code is MIT. Its data file states no license of its own,
which is one more reason it is read from its source and not copied here.

### Adding an entry

```json
{
  "id": "example",
  "name": "Example",
  "category": "Project management",
  "summary": "Issues and projects in Example.",
  "icon": {"text": "Ex", "color": "#336699"},
  "kind": "mcp",
  "url": "https://mcp.example.com/mcp",
  "auth": {"type": "mcp_oauth"},
  "docs": "https://example.com/docs/mcp"
}
```

`kind` is `mcp`, `openapi` (with `spec_url` and `base_url`) or `http`.
`auth.type` is `none`, `mcp_oauth` (the server registers clients by itself),
`oauth2` (your own app: `authorize_url`, `token_url`, and a `client_id` in
`setup`) or `bearer` (a token in a header). `setup` lists the fields to ask
for, `headers` may use them as `{name}`, and `instructions` may use
`{redirect_url}`. The file name is the id. A test loads every entry and names
each problem.

## Settings

| Setting | Default | What it does |
| --- | --- | --- |
| `connectors.port` | `7480` | The local port of the Connectors API, and the HTTPS port it is published on. |
| `connectors.engine_port` | `7481` | The local port of the engine. |
| `connectors.publish` | `tailnet` | `tailnet` publishes with `tailscale serve`. `none` leaves it on loopback for a proxy of your own, and then needs `base_url`. |
| `connectors.base_url` | the machine's `ts.net` name and the port | The address agents and sign-in redirects use. Set it only with `publish: none`. |
| `connectors.public_host` | empty | A public host name for clients outside your tailnet. It publishes nothing by itself: each group is switched on with `groups publish`. Needs the `caddy` package and a DNS record. |
| `connectors.public_port` | `7482` | The local port of the public door. |
| `connectors.registry` | `true` | List the public registry beside the verified catalog, fetched once a day. `false` lists the verified catalog alone and fetches nothing. |
| `connectors.engine_commit` | the commit this package was written for | The comind-mcp commit the engine is built from. |
| `connectors.node_version` | `20.20.2` | The Node.js release the engine runs on. |

Changing the address after services were connected means signing in to them
again: a provider remembers the redirect address it was given.

## Where things are

| Path | What |
| --- | --- |
| `/var/lib/devmachine-connectors/engine/` | The engine's database: connections, stored accounts (encrypted), groups, key hashes. |
| `/var/lib/devmachine-connectors/registry.json` | The last good copy of the public registry. Safe to delete: it is fetched again. |
| `/var/lib/devmachine-connectors/state.json` | What the API keeps itself: which catalog entry a connection came from, screen sessions. |
| `/etc/devmachine-connectors/engine.env` | The engine's own secrets. **Back this up with the database**: one is useless without the other. |
| `/etc/devmachine/connectors/env` | The admin token, as `credentials push` delivered it. |
| `/opt/devmachine-connectors/` | Node.js, the built engine and the API's code. Everything here is rebuilt by a sync. |

## Taking it away

Removing the package from the machine's list stops a sync from managing it.
It deletes nothing: a sync only adds, and your stored accounts are not
something to lose by editing a list. To remove it for good, on the machine:

```
tailscale serve --https=7480 off
systemctl disable --now devmachine-connectors devmachine-connectors-engine devmachine-connectors-token.path
rm /etc/systemd/system/devmachine-connectors*
rm -r /opt/devmachine-connectors /etc/devmachine-connectors /var/lib/devmachine-connectors /etc/devmachine/connectors
userdel devmachine-connectors
```

On a Mac, in place of the `systemctl`, the first `rm` and the `userdel` lines:

```
for name in devmachine.connectors devmachine.connectors.engine devmachine.connectors.token; do
  sudo launchctl bootout system/$name
  sudo rm /Library/LaunchDaemons/$name.plist
done
sudo dscl . -delete /Users/devmachine-connectors
```

The second `rm` deletes every stored account and key. Revoke what the
services granted from each service's own settings too: deleting a token here
does not tell the provider.

## The screen's commands

`apps/connectors/app.yml` is a `views` screen. Its sources and actions are
commands of `bin/connectors`, listed under `commands` in `package.yml`:

- Sources print the JSON a list or a form is drawn from: `connectors` (every
  connector, added or not, with its state), `setup`, `groups`, `keys`,
  `connections`, `state`, `setup-fields`, `setup-steps`, `group-members`,
  `group-keys`, `member-fields`, `tools-list`, `registry`.
- Actions read `{"values", "item", "pick"}` on their input and print
  `{"ok", ...}`: `connect`, `setup-set`, `add-custom`, `test`, `refresh`,
  `rename`, `remove`, `tools-save`, `group-new`, `group-all`, `member-set`,
  `group-delete`, `group-publish`, `group-unpublish`, `agent`, `key-rotate`,
  `key-revoke`, `registry-refresh`.
- `group-fields`, `group-set`, `tools-fields` and `tools-set` are what an
  earlier version of the screen ran. They still answer, for an app that has
  not read the new screen yet.

Try one from a terminal with `devmachine apps data connectors/connectors
connectors` and `devmachine apps run connectors/connectors forms.new-group.submit`.
`test/test_screen.py` runs every one against the real service.

## Developing it

```
python3 -m unittest discover -s packages -p 'test_*.py'
```

The service is tested against an engine that lives in memory
(`test/fake_engine.py`). `test/test_comind.py` runs the same adapter against a
real comind-mcp when `CONNECTORS_TEST_ENGINE` names one, and is skipped
otherwise.
