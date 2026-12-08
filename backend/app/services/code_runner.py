"""
services/code_runner.py
Run student code with time, output and (optionally) isolation limits.

Two backends, chosen by EXECUTION_BACKEND:

  docker  Each run gets a throwaway container: no network, read-only root
          filesystem, no capabilities, memory / CPU / process limits, and only
          its own scratch directory mounted. Use this for other people's code.

  local   A plain subprocess as the server's OS user. NOT A SANDBOX: it can
          read files and reach the network. Only for running your own code.
"""

import logging
import os
import platform
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass

from ..config import get_settings

logger = logging.getLogger(__name__)

EXEC_TIMEOUT = 10
COMPILE_TIMEOUT = 30
MAX_OUTPUT = 50_000                  # characters returned to the client
MAX_OUTPUT_ON_DISK = 5_000_000       # a program printing more than this is killed
CONTAINER_START_GRACE = 5            # seconds allowed for container startup
IS_WIN = platform.system() == "Windows"

LANGUAGES = ("python", "javascript", "cpp", "java")
BINARY = "program.exe" if IS_WIN else "program"

IMAGES = {
    "python": "python:3.12-slim",
    "node":   "node:22-slim",
    "g++":    "gcc:14",
    "binary": "gcc:14",
    "javac":  "eclipse-temurin:21-jdk",
    "java":   "eclipse-temurin:21-jdk",
}


class ExecutionUnavailable(RuntimeError):
    """The isolation backend can't run anything. Never fall back to local."""


@dataclass
class RunResult:
    stdout: str
    stderr: str
    exit_code: int
    timed_out: bool = False


class Workspace:
    """
    A throwaway directory pair. `work` is all the program can see (and the only
    thing mounted into a container); `io` holds the captured streams, out of the
    program's reach so it can't replace them with links to server files.
    """

    def __enter__(self) -> "Workspace":
        self.root = tempfile.mkdtemp(prefix="socratic-")
        self.work = os.path.join(self.root, "work")
        self.io = os.path.join(self.root, "io")
        os.mkdir(self.work)
        os.mkdir(self.io)
        return self

    def __exit__(self, *exc) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def write(self, name: str, content: str) -> None:
        with open(os.path.join(self.work, name), "w", encoding="utf-8") as f:
            f.write(content)

    def read(self, name: str, limit: int = 1_000_000) -> str:
        """Read a file the program produced. Links and pipes are refused."""
        path = os.path.join(self.work, name)
        if os.path.islink(path) or not os.path.isfile(path):
            return ""
        with open(path, "rb") as f:
            return f.read(limit).decode("utf-8", errors="replace")


def safe_env(temp_dir: str) -> dict:
    """A minimal environment, so server secrets are not inherited."""
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": temp_dir,
        "TEMP": temp_dir,
        "TMP": temp_dir,
        "LANG": "en_US.UTF-8",
        "PYTHONIOENCODING": "utf-8",
    }
    if IS_WIN:
        env["SystemRoot"] = os.environ.get("SystemRoot", r"C:\Windows")
        env["SystemDrive"] = os.environ.get("SystemDrive", "C:")
        env["PATHEXT"] = os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD")
    return env


def _local_command(program: str, args: list[str], ws: Workspace) -> list[str]:
    if program == "python":
        return [sys.executable, "-u", *args]
    if program == "binary":
        return [os.path.join(ws.work, BINARY), *args]
    return [program, *args]


def _container_user(ws: Workspace) -> str:
    """Never run as root inside the container."""
    if not IS_WIN:
        if os.getuid() != 0:
            return f"{os.getuid()}:{os.getgid()}"
        os.chmod(ws.work, 0o777)
        os.chmod(ws.root, 0o755)
    return "65534:65534"


def docker_command(program: str, args: list[str], ws: Workspace, name: str) -> list[str]:
    inner = {"python": ["python3", "-u"], "binary": [f"./{BINARY}"]}.get(program, [program])
    return [
        "docker", "run", "--rm", "--interactive", "--name", name,
        "--pull=never",              # a request must never wait on an image download
        "--network=none",
        "--read-only", "--tmpfs=/tmp:size=64m",
        "--memory=512m", "--memory-swap=512m", "--cpus=1", "--pids-limit=128",
        "--cap-drop=ALL", "--security-opt=no-new-privileges",
        "--ulimit", "fsize=10485760",
        "--log-driver=none",
        "--user", _container_user(ws),
        "--volume", f"{ws.work}:/work", "--workdir", "/work",
        "--env", "HOME=/tmp", "--env", "PYTHONIOENCODING=utf-8",
        IMAGES[program], *inner, *args,
    ]


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill the process and anything it spawned."""
    try:
        if IS_WIN:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        pass
    proc.kill()


def _read_capped(path: str) -> str:
    with open(path, "rb") as f:
        data = f.read(MAX_OUTPUT + 1)
    text = data[:MAX_OUTPUT].decode("utf-8", errors="replace").replace("\r\n", "\n")
    return text + "\n… (output truncated)" if len(data) > MAX_OUTPUT else text


def execute(
    program: str,
    args: list[str],
    ws: Workspace,
    stdin_data: str = "",
    timeout: int = EXEC_TIMEOUT,
) -> RunResult:
    """Run one program inside the workspace on the configured backend."""
    isolated = get_settings().execution_backend == "docker"
    container = f"socratic-{uuid.uuid4().hex[:12]}"
    cmd = docker_command(program, args, ws, container) if isolated else _local_command(program, args, ws)
    # The docker client needs the server's environment; the container gets none of it
    env = None if isolated else safe_env(ws.work)

    out_path, err_path, in_path = (os.path.join(ws.io, n) for n in ("stdout", "stderr", "stdin"))
    with open(in_path, "w", encoding="utf-8") as f:
        f.write(stdin_data)

    deadline = time.monotonic() + timeout + (CONTAINER_START_GRACE if isolated else 0)
    timed_out = flooded = False

    with open(out_path, "wb") as out, open(err_path, "wb") as err, open(in_path, "rb") as inp:
        try:
            proc = subprocess.Popen(
                cmd, stdin=inp, stdout=out, stderr=err, cwd=ws.work,
                env=env, start_new_session=not IS_WIN,
            )
        except FileNotFoundError:
            if isolated:
                raise ExecutionUnavailable("docker is not installed or not on PATH")
            return RunResult("", f"Command not found: {program}. Is it installed and in PATH?", 127)

        while proc.poll() is None:
            timed_out = time.monotonic() > deadline
            flooded = os.path.getsize(out_path) + os.path.getsize(err_path) > MAX_OUTPUT_ON_DISK
            if timed_out or flooded:
                if isolated:   # killing the client alone would leave the container running
                    subprocess.run(["docker", "kill", container], capture_output=True)
                _kill_tree(proc)
                proc.wait()
                break
            time.sleep(0.02)

    exit_code = 124 if timed_out else 137 if flooded else proc.returncode
    stderr = _read_capped(err_path)
    if isolated and exit_code == 125 and "docker: " in stderr:
        raise ExecutionUnavailable(stderr.strip()[:500])
    if timed_out:
        stderr = f"{stderr}\nExecution timed out ({timeout}s limit).".strip()
    if flooded:
        stderr = f"{stderr}\nStopped: the program produced too much output.".strip()
    return RunResult(_read_capped(out_path).rstrip(), stderr.rstrip(), exit_code, timed_out)


def run_code(code: str, language: str, stdin_data: str = "") -> RunResult:
    """Compile (if needed) and run a program in a throwaway workspace."""
    with Workspace() as ws:
        if language == "python":
            ws.write("code.py", code)
            return execute("python", ["code.py"], ws, stdin_data)
        if language == "javascript":
            ws.write("code.js", code)
            return execute("node", ["code.js"], ws, stdin_data)
        if language == "cpp":
            ws.write("code.cpp", code)
            compiled = execute("g++", ["-o", BINARY, "code.cpp"], ws, timeout=COMPILE_TIMEOUT)
            return compiled if compiled.exit_code != 0 else execute("binary", [], ws, stdin_data)
        if language == "java":
            ws.write("Main.java", code)
            compiled = execute("javac", ["Main.java"], ws, timeout=COMPILE_TIMEOUT)
            return compiled if compiled.exit_code != 0 else execute("java", ["-cp", ".", "Main"], ws, stdin_data)
        raise ValueError(f"Unsupported language: {language}")
