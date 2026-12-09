import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENTRYPOINT = os.path.join(ROOT, "bin", "devmachine-remote")
TASKS = os.path.join(ROOT, "tasks", "main.yml")

# Stands in for the CLI: prints its arguments, and answers `token list`.
FAKE_CLI = """#!/bin/sh
case "$*" in
  version) echo 9.9.9 ;;
  *"token list"*) echo '{"clients": ["phone"]}' ;;
  *"token add taken"*) echo 'error: a client with that name already has a token: taken' >&2; exit 1 ;;
  *"token add"*) echo '{"name": "phone", "token": "abc"}' ;;
  *) printf '%s\\n' "$@" ;;
esac
"""


def run(home, *args):
    env = dict(os.environ, HOME=home, PATH="/usr/bin:/bin")
    return subprocess.run([sys.executable, ENTRYPOINT, *args], env=env, capture_output=True, text=True)


def fake_cli(home):
    path = os.path.join(home, ".local", "bin", "devmachine")
    os.makedirs(os.path.dirname(path))
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(FAKE_CLI)
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)


class Entrypoint(unittest.TestCase):
    def test_a_command_it_does_not_know_is_refused(self):
        with tempfile.TemporaryDirectory() as home:
            for args in [[], ["shell"], ["serve"]]:
                result = run(home, *args)
                self.assertEqual(result.returncode, 2, args)
                self.assertIn("usage", result.stderr)

    def test_status_answers_before_anything_is_installed(self):
        with tempfile.TemporaryDirectory() as home:
            result = run(home, "status")
            self.assertEqual(result.returncode, 0, result.stderr)
            got = json.loads(result.stdout)
            self.assertEqual(got["version"], "")
            self.assertFalse(got["running"])
            self.assertFalse(got["configured"])
            self.assertEqual(got["public_key"], "")
            self.assertEqual(got["clients"], [])

    def test_status_reports_the_key_the_clients_and_the_configuration(self):
        with tempfile.TemporaryDirectory() as home:
            fake_cli(home)
            os.makedirs(os.path.join(home, ".ssh"))
            with open(os.path.join(home, ".ssh", "devmachine-remote.pub"), "w", encoding="utf-8") as handle:
                handle.write("ssh-ed25519 AAAAexample devmachine-remote\n")
            config = os.path.join(home, ".config", "devmachine-remote", "config")
            os.makedirs(config)
            open(os.path.join(config, "config.yml"), "w", encoding="utf-8").close()
            got = json.loads(run(home, "status").stdout)
            self.assertEqual(got["version"], "9.9.9")
            self.assertEqual(got["public_key"], "ssh-ed25519 AAAAexample devmachine-remote")
            self.assertEqual(got["clients"], ["phone"])
            self.assertTrue(got["configured"])

    def test_status_reads_the_private_network_name_and_addresses(self):
        with tempfile.TemporaryDirectory() as home:
            tools = os.path.join(home, "tools")
            os.makedirs(tools)
            fake = os.path.join(tools, "tailscale")
            with open(fake, "w", encoding="utf-8") as handle:
                handle.write(
                    "#!/bin/sh\n"
                    'echo \'{"Self": {"DNSName": "office.example.ts.net.", "TailscaleIPs": ["100.64.0.7"]}}\'\n'
                )
            os.chmod(fake, 0o755)
            env = dict(os.environ, HOME=home, PATH=tools + ":/usr/bin:/bin")
            result = subprocess.run([sys.executable, ENTRYPOINT, "status"], env=env, capture_output=True, text=True)
            got = json.loads(result.stdout)
            self.assertEqual(got["tailnet"], {"name": "office.example.ts.net", "addresses": ["100.64.0.7"]})

    def test_pubkey_prints_the_public_half_and_never_the_private(self):
        with tempfile.TemporaryDirectory() as home:
            self.assertEqual(run(home, "pubkey").returncode, 1)
            os.makedirs(os.path.join(home, ".ssh"))
            with open(os.path.join(home, ".ssh", "devmachine-remote"), "w", encoding="utf-8") as handle:
                handle.write("PRIVATE\n")
            with open(os.path.join(home, ".ssh", "devmachine-remote.pub"), "w", encoding="utf-8") as handle:
                handle.write("ssh-ed25519 AAAAexample devmachine-remote\n")
            result = run(home, "pubkey")
            self.assertEqual(result.stdout, "ssh-ed25519 AAAAexample devmachine-remote\n")
            self.assertNotIn("PRIVATE", result.stdout + run(home, "status").stdout)

    def test_pair_and_revoke_reach_the_cli_with_the_accounts_token_file(self):
        with tempfile.TemporaryDirectory() as home:
            fake_cli(home)
            tokens = os.path.join(home, ".config", "devmachine-remote", "tokens")
            self.assertEqual(json.loads(run(home, "pair", "phone").stdout), {"name": "phone", "token": "abc"})
            self.assertEqual(
                run(home, "revoke", "phone").stdout.split(),
                ["--format", "json", "remote", "token", "rm", "phone", "--token-file", tokens],
            )
            self.assertEqual(json.loads(run(home, "clients").stdout), {"clients": ["phone"]})

    def test_a_refusal_from_the_cli_is_passed_on(self):
        with tempfile.TemporaryDirectory() as home:
            fake_cli(home)
            result = run(home, "pair", "taken")
            self.assertEqual(result.returncode, 1)
            self.assertIn("already has a token", result.stderr)
            self.assertNotIn("error: ", result.stderr)

    def test_pair_wants_one_name(self):
        with tempfile.TemporaryDirectory() as home:
            fake_cli(home)
            for args in [["pair"], ["pair", "a", "b"], ["revoke"]]:
                self.assertEqual(run(home, *args).returncode, 2, args)

    def test_a_missing_cli_says_how_to_get_it(self):
        with tempfile.TemporaryDirectory() as home:
            result = run(home, "pair", "phone")
            self.assertEqual(result.returncode, 1)
            self.assertIn("sync", result.stderr)


class Install(unittest.TestCase):
    def test_a_sync_never_replaces_the_key_or_the_clients(self):
        with open(TASKS, encoding="utf-8") as handle:
            tasks = handle.read()
        self.assertIn('creates: "{{ devmachine_devmachine_remote_key }}"', tasks)
        self.assertIn("force: false", tasks)


if __name__ == "__main__":
    unittest.main()
