"""Run shell commands directly without the agent loop."""

import subprocess
import time
from xun import ExtensionContext, Command
from xun.core.types import CancelledError


def _signal_process(process: subprocess.Popen[str]) -> None:
    try:
        if process.poll() is None:
            process.terminate()
    except OSError:
        pass


def run_shell(agent, args: list[str]):
    """Execute a shell command and display output.

    Usage:
        /sh <command...>
    """
    if not args:
        raise ValueError("Usage: /sh <command...>")

    command = " ".join(args)
    agent.display_info(f"$ {command}")

    deadline = time.monotonic() + 300
    process = subprocess.Popen(
        command,
        shell=True,
        executable="/bin/bash",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=agent.workspace.workdir,
    )  # nosec B602

    try:
        while True:
            try:
                stdout, stderr = process.communicate(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                if agent.cancel_event.is_set():
                    _signal_process(process)
                    process.communicate(timeout=5)
                    raise CancelledError(f"Command `{command}` was cancelled.")
                if time.monotonic() >= deadline:
                    _signal_process(process)
                    process.communicate(timeout=5)
                    raise RuntimeError(f"Command timed out after {deadline}s.")
    except KeyboardInterrupt:
        _signal_process(process)
        process.communicate(timeout=5)
        raise

    if stdout:
        agent.display_info(stdout.rstrip())
    if stderr:
        agent.display_error(stderr.rstrip())
    if process.returncode != 0:
        agent.display_error(f"Exit code: {process.returncode}")


def setup_extension(ctx: ExtensionContext) -> None:
    ctx.agent.command.register(
        Command(name="sh", handler=run_shell, override=True)
    )