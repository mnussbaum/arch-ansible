"""Running a command on a terminal of its own and answering its prompts, as a
person typing at it would. Scripts read passphrases from the terminal, not
stdin, so a pipe can't answer them."""

import os
import pty
import re
import select
import signal
import time
from dataclasses import dataclass

# Typed a line at a time, so a long answer doesn't overflow the terminal's
# input buffer.
KEYSTROKE_PAUSE = 0.05


@dataclass(frozen=True, kw_only=True)
class Answer:
    # A regex for the prompt.
    prompt: str
    reply: str


def type_reply(fd, reply):
    for piece in reply.splitlines(keepends=True):
        os.write(fd, piece.encode())
        time.sleep(KEYSTROKE_PAUSE)


def read_available(fd):
    """What the terminal has output, "" once nothing is waiting, None at its end."""
    ready, _, _ = select.select([fd], [], [], 1)
    if not ready:
        return ""

    try:
        chunk = os.read(fd, 4096)
    except OSError:
        return None

    return chunk.decode(errors="replace") if chunk else None


def run_answering(command, answers, cwd, log_path, timeout=600, stop_at=None):
    """Run `command` with bash in `cwd` on a new terminal, typing each answer's
    reply once its prompt appears, in order; returns (exit code, output).

    Output matching `stop_at` kills the command, for a prompt that means it
    failed and would otherwise wait forever.
    """
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(cwd)
        os.execvp("bash", ["bash", "-c", command])

    pending = list(answers)
    output = ""
    searched = 0
    deadline = time.monotonic() + timeout
    with open(log_path, "a") as log:
        log.write(f"\n$ {command}\n")
        while (text := read_available(fd)) is not None:
            output += text
            log.write(text)
            log.flush()
            if pending and (
                match := re.compile(pending[0].prompt).search(output, searched)
            ):
                searched = match.end()
                type_reply(fd, pending.pop(0).reply)

            if stop_at and re.search(stop_at, output):
                os.kill(pid, signal.SIGKILL)
                break

            if time.monotonic() > deadline:
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)
                os.close(fd)
                raise TimeoutError(
                    f"{command} still running after {timeout}s:\n{output[-3000:]}"
                )

    _, status = os.waitpid(pid, 0)
    os.close(fd)

    return os.waitstatus_to_exitcode(status), output
