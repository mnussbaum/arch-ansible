"""Commands quoted from the docs, so a test runs what a doc tells a person to
type, and fails once the doc says something else."""

import re
import shlex
from pathlib import Path

DOCS = Path(__file__).resolve().parents[2] / "docs"
FENCE = re.compile(r"^```[^\n]*\n(.*?)^```", re.MULTILINE | re.DOTALL)


def code_lines(doc):
    """Every line in the doc's fenced code blocks, stripped."""
    text = (DOCS / doc).read_text()

    return {
        line.strip() for block in FENCE.findall(text) for line in block.splitlines()
    }


def doc_command(doc, command, replace=None, extra_args=()):
    """`command`, which must be a line of one of `doc`'s code blocks, with the
    `replace` substitutions made and `extra_args` appended."""
    if command not in code_lines(doc):
        raise AssertionError(f"docs/{doc} no longer has this command: {command}")

    for old, new in (replace or {}).items():
        command = command.replace(old, new)

    return " ".join([command, *(shlex.quote(str(a)) for a in extra_args)])
