# devmachine-remote

> **Warning: install this only on a machine the internet cannot reach, and
> at your own risk.**
>
> The account this package sets up holds a key that your workspaces accept.
> Put it on a computer at home or at the office, behind a router, reachable
> only through your private network. **Never install it on a server with a
> public address**, such as a VPS: whoever breaks into that server reaches
> every workspace you allowed, and can run commands in them.
>
> You choose to run it. It widens how your workspaces can be reached, and no
> setting makes that risk zero. If you are not sure the machine is private,
> do not install it.

Makes one account a [Devmachine Remote](https://mydevmachine.sh/how-it-works/devmachine-remote/):
a second computer that answers for you, so a phone or another program can
start and drive sessions in your workspaces while your own computer is off.

Put it on a workspace of its own, on a machine that stays on and that the
internet cannot reach:

```
devmachine workspaces new devmachine-remote --machine office --packages devmachine-remote
devmachine sync --machine office
```

[The guide](https://mydevmachine.sh/guides/devmachine-remote/) goes on from
there: letting it reach a workspace, pairing a client, the first call.

## What a sync does

- Installs the devmachine CLI for the account, from its release.
- Makes an SSH key in `~/.ssh/devmachine-remote`. The private half never
  leaves the account, and a later sync never replaces it.
- Makes an empty token file. `devmachine remote pair` adds the first client.
- Keeps `devmachine remote serve` running: a user systemd unit plus linger on
  Linux, a launch daemon on macOS. It listens on loopback only.
- Publishes that port inside your private network with `tailscale serve`,
  which is also what tells the Remote who is calling.

The Remote reaches nothing until you say so with `devmachine remote allow`,
and each workspace it reaches needs the `devmachine-remote-gate` package,
which `allow` adds for you.

## Settings

| Setting | Default | What it does |
| --- | --- | --- |
| `devmachine-remote.port` | `7433` | The local port, and the one it is published on. |
| `devmachine-remote.publish` | `https` | `https` or `http` through `tailscale serve`, or `none` to stay on loopback. `https` needs HTTPS certificates turned on for your tailnet. |
| `devmachine-remote.allow_logins` | `[]` | The only private-network logins answered. Empty answers any login that holds a token. |
| `devmachine-remote.version` | the release this package was written for | The CLI release to install. |
| `devmachine-remote.install` | `true` | `false` when the account already has a CLI at `~/.local/bin/devmachine`. |

## Where it must not run

Not on a server with a public address. The account holds a key that the
workspaces you allowed accept, so whoever took that server would reach them.

## Taking it away

`devmachine remote deny` each workspace it reaches and sync their machines,
then `devmachine workspaces destroy` the Remote's workspace. Its key and its
tokens go with the account. On a Mac, also remove
`/Library/LaunchDaemons/devmachine.remote.<account>.plist`, which lives
outside the account's home.
