import importlib.machinery
import importlib.util
import os
import pwd
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LAUNCH = os.path.join(ROOT, "files", "launch", "launch")

loader = importlib.machinery.SourceFileLoader("connectors_launch", LAUNCH)
spec = importlib.util.spec_from_loader("connectors_launch", loader)
launch = importlib.util.module_from_spec(spec)
loader.exec_module(launch)

ME = pwd.getpwuid(os.getuid()).pw_name


class EnvFiles(unittest.TestCase):
    def test_it_reads_what_the_cli_and_the_role_write(self):
        text = "# Written by the devmachine CLI.\nCONNECTORS_ADMIN_TOKEN='it'\\''s a $token'\nVAULT_KEY=abc+/=\n" \
               'QUOTED="two words"\nnot a line\n=nothing\nBAD-NAME=x\n'
        self.assertEqual(launch.read_env(text), {
            "CONNECTORS_ADMIN_TOKEN": "it's a $token", "VAULT_KEY": "abc+/=", "QUOTED": "two words"})

    def test_the_words_after_the_two_dashes_are_the_command(self):
        self.assertEqual(launch.parse(["--user", "u", "--env-file", "a", "--optional-env-file", "b", "--", "node", "--", "x"]),
                         ("u", ["a"], ["b"], ["node", "--", "x"]))
        self.assertEqual(launch.parse(["--user", "u", "node"])[3], [])


class Launch(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.env_file = os.path.join(self.folder.name, "engine.env")
        with open(self.env_file, "w", encoding="utf-8") as handle:
            handle.write("VAULT_KEY=from-the-file\n")

    def run_it(self, *args):
        env = {key: value for key, value in os.environ.items() if key != "VAULT_KEY"}
        return subprocess.run([sys.executable, LAUNCH, *args], env=dict(env, KEPT="yes"), capture_output=True, text=True)

    def test_the_service_starts_with_the_secrets_and_what_launchd_set(self):
        result = self.run_it("--user", ME, "--env-file", self.env_file, "--optional-env-file", "/nonexistent/env", "--",
                             "/bin/sh", "-c", 'echo "$VAULT_KEY $KEPT $(id -un)"')
        self.assertEqual((result.returncode, result.stdout.strip()), (0, "from-the-file yes " + ME), result.stderr)

    def test_a_required_file_that_is_missing_stops_it(self):
        result = self.run_it("--user", ME, "--env-file", "/nonexistent/env", "--", "/bin/echo", "ran")
        self.assertEqual((result.returncode, result.stdout), (1, ""))
        self.assertIn("/nonexistent/env cannot be read", result.stderr)

    def test_an_account_that_does_not_exist_stops_it(self):
        result = self.run_it("--user", "nobody-by-this-name", "--", "/bin/echo", "ran")
        self.assertEqual((result.returncode, result.stdout), (1, ""))
        self.assertIn("cannot run as nobody-by-this-name", result.stderr)

    def test_nothing_to_run_is_a_usage_error(self):
        self.assertEqual(self.run_it("--user", ME).returncode, 2)
        self.assertEqual(self.run_it("--", "/bin/echo").returncode, 2)


if __name__ == "__main__":
    unittest.main()
