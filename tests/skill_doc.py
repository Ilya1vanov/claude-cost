"""Takes the shipped Startup skill apart, to run its commands and scripts as a reader would."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

DOC = Path(__file__).resolve().parent.parent / "skills" / "startup-optimize" / "SKILL.md"
FENCED = re.compile(r"^ *```[^\n]*\n(.*?)^ *```", re.S | re.M)


def commands() -> list[str]:
    """Every `claude-cost ...` command in an inline code span or a fenced block."""
    text = DOC.read_text()
    fenced = [line.strip() for block in FENCED.findall(text) for line in block.splitlines()]
    spans = re.findall(r"`([^`\n]+)`", text)
    return sorted({c for c in spans + fenced if c.startswith("claude-cost ")})


def script(marker: str) -> str:
    """The fenced block whose first line is the comment `# <marker>`."""
    found = [b for b in FENCED.findall(DOC.read_text()) if b.startswith(f"# {marker}\n")]
    assert len(found) == 1, f"the skill must hold one `# {marker}` block, found {len(found)}"
    return found[0]


class Skill:
    """The skill's scripts saved in `folder`, run against the real CLI at the time `now`.
    `cost` stands in for the installed command, to pass where a script takes it."""

    def __init__(self, folder: Path, env: dict[str, str], now: str):
        self.folder = folder
        folder.mkdir(exist_ok=True)
        self.env = {**os.environ, **env, "CLAUDE_COST_UPDATE_CHECK": "0"}
        self.cost = folder / "claude-cost"
        self.cost.write_text(
            f"#!{sys.executable}\n"
            "import os, sys\nfrom datetime import datetime\nfrom claude_cost import cli\n"
            f"sys.exit(cli.main(sys.argv[1:], env=os.environ, now=datetime.fromisoformat({now!r})))\n")
        self.cost.chmod(0o755)

    def run(self, marker: str, *args) -> subprocess.CompletedProcess:
        path = self.folder / marker
        path.write_text(script(marker))
        return subprocess.run([sys.executable, str(path), *map(str, args)],
                              capture_output=True, text=True, env=self.env)

    def read(self, name: str):
        text = (self.folder / name).read_text()
        return json.loads(text) if name.endswith(".json") else text
