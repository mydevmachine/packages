"""The use-devmachine skill names every command group of the CLI.

An agent reads SKILL.md first and the long command reference only when it has
a reason to, so a group missing from SKILL.md is one it does not know exists.
"""
import json
import re
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parents[2] / "packages/devmachine-skills/skills/use-devmachine"

# Groups a person never types, each with the reason.
LEFT_OUT = {
    "ssh-proxy": "ssh runs it from the aliases the CLI writes",
}

FENCE = re.compile(r"^(```|~~~)")


def groups(reference):
    """The command names in the page's "## " headings, outside code fences."""
    found, fenced = [], False
    for line in reference.splitlines():
        if FENCE.match(line):
            fenced = not fenced
        elif not fenced and line.startswith("## "):
            for name in line[3:].split(","):
                word = name.split()[0]
                if re.fullmatch(r"[a-z][a-z-]*", word) and word not in found:
                    found.append(word)
    return found


def missing(reference, skill):
    return [
        g for g in groups(reference)
        if g not in LEFT_OUT and not re.search(rf"devmachine (--format json )?{re.escape(g)}(?![\w-])", skill)
    ]


class SkillNamesCommands(unittest.TestCase):
    def test_every_group_is_named(self):
        reference = (SKILL / "references/commands.md").read_text(encoding="utf-8")
        self.assertIn("hub", groups(reference))
        self.assertEqual(
            missing(reference, (SKILL / "SKILL.md").read_text(encoding="utf-8")), [],
            "name these command groups in use-devmachine/SKILL.md, or add them to LEFT_OUT with a reason",
        )

    def test_the_description_fits_the_agent_skills_limit(self):
        for skill in sorted(SKILL.parent.glob("*/SKILL.md")):
            line = re.search(r"^description: (.*)$", skill.read_text(encoding="utf-8"), re.M).group(1)
            text = json.loads(line) if line.startswith('"') else line
            with self.subTest(skill=skill.parent.name):
                self.assertLessEqual(len(text), 1024)

    def test_a_group_the_skill_does_not_name_is_found(self):
        page = "## hub\n```\n## not a heading\n```\n## ssh, mosh\n## The command log\n"
        self.assertEqual(groups(page), ["hub", "ssh", "mosh"])
        self.assertEqual(missing(page, "`devmachine ssh` and `devmachine hub-x`"), ["hub", "mosh"])


if __name__ == "__main__":
    unittest.main()
