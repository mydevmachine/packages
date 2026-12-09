import os
import shutil
import subprocess
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GATE = os.path.join(ROOT, "files", "devmachine-remote-gate")
TASKS = os.path.join(ROOT, "tasks", "main.yml")


class Gate(unittest.TestCase):
    """The gate against a real tmux, on a server of its own."""

    def setUp(self):
        if not shutil.which("tmux"):
            self.skipTest("tmux is not installed")
        # tmux refuses a socket path longer than a socket name can be.
        self.dir = tempfile.mkdtemp(prefix="dm-gate-", dir="/tmp")
        self.home = os.path.join(self.dir, "home")
        os.makedirs(os.path.join(self.home, "dev", "acme web"))
        self.env = dict(os.environ, TMUX_TMPDIR=self.dir, HOME=self.home, SHELL="/bin/sh")
        self.env.pop("TMUX", None)

    def tearDown(self):
        subprocess.run(["tmux", "kill-server"], env=self.env, capture_output=True)
        shutil.rmtree(self.dir, ignore_errors=True)

    def gate(self, command, stdin=""):
        env = dict(self.env)
        if command is not None:
            env["SSH_ORIGINAL_COMMAND"] = command
        return subprocess.run(["/bin/sh", GATE], env=env, input=stdin, capture_output=True, text=True)

    def ok(self, command, stdin=""):
        result = self.gate(command, stdin)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def screen(self, name, wanted):
        out = ""
        for _ in range(50):
            out = self.ok("devmachine-remote-gate 1 screen %s 300" % name)
            if wanted in out:
                return out
            time.sleep(0.2)
        self.fail("the screen never showed %r:\n%s" % (wanted, out))

    def test_anything_that_is_not_a_gate_command_is_refused(self):
        for command in [
            None,
            "",
            "sh",
            "/bin/sh -s",
            "cat /etc/passwd",
            "true; id",
            "true id",
            "scp -t .",
            "devmachine-remote-gate",
            "devmachine-remote-gate 1",
            "devmachine-remote-gate 2 sessions",
            "devmachine-remote-gate 1 shell",
            "devmachine-remote-gate 1 sessions extra",
            "devmachine-remote-gate 1 kill",
            "devmachine-remote-gate 1 kill a b",
            "devmachine-remote-gate 1 kill a;id",
            "devmachine-remote-gate 1 kill $(id)",
            "devmachine-remote-gate 1 kill a.b",
            "devmachine-remote-gate 1 send web 2",
            "devmachine-remote-gate 1 screen web 0",
            "devmachine-remote-gate 1 screen web 5001",
            "devmachine-remote-gate 1 screen web -5",
            "devmachine-remote-gate 1 screen web 1;id",
            "devmachine-remote-gate 1 new *",
            "devmachine-remote-gate 1 new caf\u00e9",
            "devmachine-remote-gate 1 screen web \u0663",
        ]:
            result = self.gate(command)
            self.assertEqual(result.returncode, 64, "%r was not refused: %s" % (command, result.stdout))
            self.assertEqual(result.stdout, "", command)
            self.assertIn("devmachine-remote-gate:", result.stderr)

    def test_the_login_check_passes(self):
        self.assertEqual(self.ok("true"), "")

    def test_a_session_is_started_typed_into_read_and_ended(self):
        self.assertEqual(self.ok("devmachine-remote-gate 1 new web", "~/dev/acme web\necho started-$((40+2)); pwd\n"), "")
        self.assertEqual(self.ok("devmachine-remote-gate 1 new web").strip(), "@@EXISTS@@")
        self.ok("devmachine-remote-gate 1 new web-2")

        self.ok("devmachine-remote-gate 1 send web 1", "echo \"it's quoted\" '$HOME-literal'; echo typed-$((1+1))")
        self.ok("devmachine-remote-gate 1 send web 0", "echo never-$((7*6))")

        out = self.screen("web", "typed-2")
        for wanted in ["started-42", "dev/acme web", "it's quoted $HOME-literal", "echo never-$((7*6))"]:
            self.assertIn(wanted, out)
        self.assertNotIn("never-42", out)
        self.assertNotIn("typed-2", self.ok("devmachine-remote-gate 1 screen web-2 300"))

        listed = self.ok("devmachine-remote-gate 1 sessions")
        for marker in ["@@NOW@@", "@@SESSIONS@@", "@@PANES@@", "@@PS@@", "@@GIT@@"]:
            self.assertIn(marker, listed)
        rows = listed.split("@@SESSIONS@@\n")[1].split("@@PANES@@")[0].splitlines()
        self.assertEqual(sorted(row.split("\t")[0] for row in rows), ["web", "web-2"])
        self.assertEqual(len(rows[0].split("\t")), 7)

        self.assertEqual(self.ok("devmachine-remote-gate 1 kill web"), "")
        for command in ["kill web", "screen web 10", "send web 1"]:
            self.assertEqual(self.ok("devmachine-remote-gate 1 " + command, "x").strip(), "@@NOT_FOUND@@")
        self.ok("devmachine-remote-gate 1 screen web-2 10")

    def test_keys_stop_a_command_and_only_named_keys_pass(self):
        self.ok("devmachine-remote-gate 1 new web", "\nsleep 300\n")
        time.sleep(0.5)
        self.assertEqual(self.ok("devmachine-remote-gate 1 keys web C-c"), "")
        self.ok("devmachine-remote-gate 1 send web 1", "echo after-$((2+2))")
        self.assertIn("after-4", self.screen("web", "after-4"))
        self.assertEqual(self.ok("devmachine-remote-gate 1 keys gone Enter").strip(), "@@NOT_FOUND@@")
        for command in [
            "keys web",
            "keys web kill-server",
            "keys web Enter -X",
            "keys web C-C",
            "keys web C-\u00e9",
            "keys web C-cc",
            "keys web x",
            "keys web " + " ".join(["Enter"] * 33),
        ]:
            self.assertEqual(self.gate("devmachine-remote-gate 1 " + command).returncode, 64, command)

    def test_run_gives_the_output_and_the_exit_code_back(self):
        out = self.ok("devmachine-remote-gate 1 run", "echo \"it's out\"; echo err >&2; exit 7")
        self.assertIn("it's out\nerr\n", out)
        self.assertTrue(out.endswith("\n@@EXIT@@ 7\n"), out)
        self.assertEqual(self.gate("devmachine-remote-gate 1 run").returncode, 64)
        self.assertEqual(self.gate("devmachine-remote-gate 1 run now", "id").returncode, 64)

    def test_a_long_output_is_cut(self):
        out = self.ok("devmachine-remote-gate 1 run", "yes 0123456789 | head -c 3000000")
        body = out.rsplit("\n@@EXIT@@ ", 1)[0]
        self.assertEqual(len(body), 1048577)

    def test_a_long_text_arrives_whole(self):
        got = os.path.join(self.dir, "got")
        self.ok("devmachine-remote-gate 1 new long", "\nstty -icanon -echo; cat > %s\n" % got)
        time.sleep(0.5)
        text = "0123456789" * 20000
        self.ok("devmachine-remote-gate 1 send long 0", text)
        for _ in range(50):
            if os.path.exists(got) and os.path.getsize(got) == len(text):
                break
            time.sleep(0.2)
        with open(got, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), text)

    def test_a_new_session_with_no_folder_starts_at_home(self):
        self.ok("devmachine-remote-gate 1 new web", "\npwd\n")
        self.assertIn(self.home, self.screen("web", self.home))

    def test_text_that_looks_like_a_key_name_is_typed_as_text(self):
        self.ok("devmachine-remote-gate 1 new web")
        self.ok("devmachine-remote-gate 1 send web 0", "C-c Enter Up")
        self.assertIn("C-c Enter Up", self.screen("web", "C-c Enter Up"))

    def test_no_tmux_is_said_not_failed(self):
        env = dict(self.env, PATH="/nonexistent", SSH_ORIGINAL_COMMAND="devmachine-remote-gate 1 sessions")
        result = subprocess.run(["/bin/sh", GATE], env=env, capture_output=True, text=True)
        # The gate adds the usual places to PATH itself, so a computer that
        # has tmux there still finds it.
        if shutil.which("tmux", path="/usr/local/bin:/opt/homebrew/bin:/opt/local/bin"):
            self.skipTest("tmux is where the gate itself looks")
        self.assertEqual(result.stdout.strip(), "@@NO_TMUX@@")


class Install(unittest.TestCase):
    def test_the_key_can_do_nothing_but_run_the_gate(self):
        with open(TASKS, encoding="utf-8") as handle:
            tasks = handle.read()
        self.assertIn('restrict,from="', tasks)
        self.assertIn('command="{{ devmachine_devmachine_remote_gate_path }}"', tasks)


if __name__ == "__main__":
    unittest.main()
