"""
Newcomer test: do the example files work when they are copied as the README says?

Until v2.0.1 they did not. examples/settings.json had the wrong shape and an
install path that was never filled in, so Claude Code ran no hook and showed no
error. Every other test called the hook scripts directly and stayed green.

So this test never names a hook script. It builds an empty home folder, copies
the files into it, reads the settings exactly as they are, and runs whatever
commands it finds there, by the rules of https://code.claude.com/docs/en/hooks:

- An event holds a list of groups, a group holds a "hooks" list of commands.
  An entry without that inner list is ignored without an error (not in the
  documentation; observed with Claude Code 2.1.236).
- Values under "env" reach the command as written. $HOME in them stays text
  (also observed, not documented).
- A command runs through `sh -c`, in the project folder, with JSON on stdin.
- Exit code 2 blocks. Any other failure lets the tool call through, which is why
  a wrong path switches the hook off instead of breaking anything visibly.

Run with: python3 -m unittest tests.test_install -v
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from unittest import TestCase, main

ROOT = Path(__file__).resolve().parent.parent

# Only what a fresh clone needs to run. The rest is left out to keep the copy small.
NOT_COPIED = shutil.ignore_patterns(".git", ".context", "evals", "__pycache__")


def matches(matcher, tool):
    """The matcher rules of the hooks documentation."""
    if matcher in (None, "", "*"):
        return True
    if re.fullmatch(r"[\w\- ,|]+", matcher):
        return tool in [name.strip() for name in re.split(r"[|,]", matcher)]
    return re.search(matcher, tool) is not None


class NewcomerInstallTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # The space is on purpose: an unquoted path in the settings would break on it.
        self.home = Path(tmp.name) / "new user"
        install = self.home / ".parse-prompt"
        shutil.copytree(ROOT, install, ignore=NOT_COPIED)
        (self.home / ".claude").mkdir()
        shutil.copy(install / "examples" / "settings.json", self.home / ".claude" / "settings.json")
        self.settings = json.loads((self.home / ".claude" / "settings.json").read_text(encoding="utf-8"))

        self.project = self.home / "project"
        (self.project / ".git").mkdir(parents=True)  # the hook only acts in a project folder

    def follow_readme(self, existing_settings=None):
        """Run the commands of the README's install section in a second empty home folder."""
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        section = readme.split("\n## Install\n")[1].split("\n## ")[0]
        commands = "\n".join(re.findall(r"```bash\n(.*?)```", section, re.DOTALL))
        # The clone is replaced by a copy of this checkout: the test needs no network
        # and has to see the files of this commit. The prompt log is optional.
        commands = re.sub(r"(?m)^(git clone|sqlite3) .*$", "", commands)
        home = self.home / "readme"
        project = home / "project"
        project.mkdir(parents=True)
        shutil.copytree(ROOT, home / ".parse-prompt", ignore=NOT_COPIED)
        env = {"PATH": os.environ["PATH"], "HOME": str(home)}
        subprocess.run(["git", "init", "-q"], cwd=project, env=env, check=True)
        if existing_settings is None:
            subprocess.run(["sh", "-e", "-c", commands], cwd=project, env=env, check=True, timeout=30)
        else:
            (home / ".claude").mkdir()
            (home / ".claude" / "settings.json").write_text(existing_settings, encoding="utf-8")
            # No -e here: some versions of cp report a file that -n left alone as a failure.
            subprocess.run(["sh", "-c", commands], cwd=project, env=env, timeout=30)
        return home, project

    def fire(self, event, tool=None, **fields):
        """Run every command Claude Code would run for this event, return the results."""
        # Nothing is inherited except PATH: a PARSE_PROMPT_ROOT of the developer
        # running this test would hide a wrong path in the settings.
        env = {"PATH": os.environ["PATH"], "HOME": str(self.home), "PYTHONDONTWRITEBYTECODE": "1"}
        env.update(self.settings.get("env", {}))
        payload = {"session_id": "test", "cwd": str(self.project), "hook_event_name": event, **fields}
        if tool:
            payload["tool_name"] = tool
        results = []
        for group in self.settings["hooks"].get(event, []):
            if not isinstance(group.get("hooks"), list):
                continue  # ignored without an error, like Claude Code does
            if tool and not matches(group.get("matcher"), tool):
                continue
            for hook in group["hooks"]:
                if hook.get("type") == "command":
                    results.append(subprocess.run(
                        ["sh", "-c", hook["command"]], input=json.dumps(payload),
                        capture_output=True, text=True, env=env, cwd=self.project, timeout=30))
        return results

    def send_prompt(self):
        return self.fire("UserPromptSubmit", prompt="please fix the login bug")

    def is_blocked(self, tool, **tool_input):
        return any(r.returncode == 2 for r in self.fire("PreToolUse", tool, tool_input=tool_input))

    def write(self, name):
        """Write a file the way the agent does: only if no hook blocks it."""
        path = self.project / name
        if self.is_blocked("Write", file_path=str(path), content="x"):
            return False
        path.parent.mkdir(exist_ok=True)
        path.write_text("x", encoding="utf-8")
        return True

    def test_every_command_in_the_settings_runs(self):
        # A wrong path fails with 127, which Claude Code lets pass. Here it must not.
        results = (self.send_prompt()
                   + self.fire("PreToolUse", "Write", tool_input={"file_path": ".context/prompt-analysis.md"})
                   + self.fire("Stop"))
        listed = sum(len(groups) for groups in self.settings["hooks"].values())
        self.assertGreaterEqual(len(results), listed, "Claude Code would ignore entries of the settings")
        for r in results:
            self.assertEqual(r.returncode, 0, "%s\n%s" % (r.args[-1], r.stderr))

    def test_readme_installs_the_skill_and_the_settings(self):
        home, _ = self.follow_readme()
        skill = home / ".claude" / "skills" / "parse-prompt" / "SKILL.md"  # <name>/SKILL.md, or it isn't found
        self.assertTrue(skill.is_file(), "the README doesn't install the skill, /parse-prompt is unknown")
        self.assertIn("\nname: parse-prompt\n", skill.read_text(encoding="utf-8"))
        self.assertEqual((home / ".claude" / "settings.json").read_bytes(),
                         (ROOT / "examples" / "settings.json").read_bytes())

    def test_readme_never_overwrites_existing_settings(self):
        # People paste all the blocks at once, without reading "if you have none yet".
        mine = '{"model": "my-own-choice"}'
        home, _ = self.follow_readme(existing_settings=mine)
        self.assertEqual((home / ".claude" / "settings.json").read_text(encoding="utf-8"), mine)
        # The commands did run: the skill is there.
        self.assertTrue((home / ".claude" / "skills" / "parse-prompt" / "SKILL.md").is_file())

    def test_readme_keeps_the_analyses_out_of_git(self):
        # Asks git instead of reading the line: only the effect counts.
        _, project = self.follow_readme()
        ignored = subprocess.run(["git", "check-ignore", "-q", ".context/prompt-analysis.md"], cwd=project)
        self.assertEqual(ignored.returncode, 0, "git would commit the analyses, which quote whole prompts")

    def test_write_without_an_analysis_is_blocked(self):
        self.send_prompt()
        self.assertFalse(self.write("app.py"), "the write went through without an analysis")

    def test_write_with_an_analysis_passes_until_the_next_prompt(self):
        self.send_prompt()
        self.assertFalse(self.write("app.py"), "the write went through without an analysis")
        self.assertTrue(self.write(".context/prompt-analysis.md"), "the analysis itself was blocked")
        self.assertTrue(self.write("app.py"), "the write was blocked although the analysis exists")
        self.send_prompt()
        self.assertFalse(self.write("app.py"), "an old analysis must not count for a new prompt")

    def test_bash_passes_while_write_is_blocked(self):
        self.send_prompt()
        self.assertFalse(self.is_blocked("Bash", command="date"), "Bash was blocked")
        # Without this line the test would also pass with a hook that never runs.
        self.assertTrue(self.is_blocked("Write", file_path="app.py"), "the hook isn't active")

    def test_hooks_leave_no_password_behind(self):
        # Without the optional prompt log, which stores whole prompts on purpose
        # (see "Privacy" in the README).
        secret = "hunter2-made-up"
        results = (self.fire("UserPromptSubmit", prompt="log in with password: %s please" % secret)
                   + self.fire("Stop"))
        self.assertTrue(results, "no hook ran")
        for r in results:
            self.assertNotIn(secret, r.stdout + r.stderr)
        written = [p for p in self.home.rglob("*")
                   if p.is_file() and self.home / ".parse-prompt" / "tests" not in p.parents
                   and secret.encode() in p.read_bytes()]
        self.assertEqual(written, [])


if __name__ == "__main__":
    main()
