# devmachine-remote-gate

Lets a [Devmachine Remote](https://mydevmachine.sh/how-it-works/devmachine-remote/)
drive this account's tmux sessions and run a command in it, without a shell
of its own.

A Remote is a second computer that answers for you while yours is off. It
logs in to a workspace with a key of its own. This package is what that key
is allowed to do: sshd runs `devmachine-remote-gate` in place of whatever the
key asks for, and the gate knows the commands below.

| Command | What it does |
| --- | --- |
| `sessions` | lists the account's tmux sessions |
| `new <name>` | starts a session |
| `send <name> <0\|1>` | types text into one; `1` presses Return |
| `screen <name> <lines>` | prints what one shows |
| `kill <name>` | ends one |
| `keys <name> <key>...` | presses named keys in one, such as `Escape` or `C-c` |
| `run` | runs one command outside any session and gives back its output and exit code |

Anything else is refused and noted in the system log under
`devmachine-remote-gate`. The key gets no terminal, no forwarding and no file
transfer, and is accepted only from the addresses you name.

## Use it

Add it to each workspace a Remote may reach, and say which Remotes:

```yaml
workspaces:
  - name: alice
    machine: main
    packages: [dev, devmachine-remote-gate]
    settings:
      devmachine-remote-gate.remotes:
        - name: office
          key: ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIexamplekeyexamplekeyexamplekeyexamplekeyexa
          from: 100.64.0.7
```

A workspace without this package cannot be reached by a Remote at all.

## Taking a Remote away

Take it out of `remotes` and sync. This package writes its keys as one
block and owns every line in it, so the key is gone on that sync. An empty
list removes the block.

## What it does not protect

Text a Remote types into a shell runs as a command in this account. A Remote
you let reach a workspace can do there what that workspace's own login can,
including with `sudo` or Docker when the account has them. The gate decides
which accounts a Remote reaches and keeps it out of the administrative
account; it is not a sandbox inside the account.

Machines that take logins through Tailscale SSH skip `authorized_keys`, so
the gate does not apply to a login that arrives that way. Reach those machines
through sshd.
