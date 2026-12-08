"""
Container isolation. The first group checks how containers are launched and runs
anywhere. The second needs a real Docker daemon and EXECUTION_BACKEND=docker
(CI does this) and tries to break out.
"""

import os
import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

from app import config
from app.main import app
from app.services import code_runner
from app.services.code_runner import Workspace, docker_command, execute, run_code

HARDENING = [
    "--network=none", "--read-only", "--cap-drop=ALL",
    "--security-opt=no-new-privileges", "--pids-limit=128", "--memory=512m", "--pull=never",
]


def test_container_is_locked_down_and_sees_only_its_scratch_directory():
    with Workspace() as ws:
        cmd = docker_command("python", ["code.py"], ws, "name")
        assert all(flag in cmd for flag in HARDENING)
        assert [cmd[i + 1] for i, a in enumerate(cmd) if a == "--volume"] == [f"{ws.work}:/work"]
        assert not cmd[cmd.index("--user") + 1].startswith("0:")


def test_missing_docker_is_reported_and_never_falls_back_to_local(monkeypatch):
    monkeypatch.setenv("EXECUTION_BACKEND", "docker")
    config.get_settings.cache_clear()
    launched = []

    def no_docker(cmd, **kwargs):
        launched.append(cmd[0])
        raise FileNotFoundError

    monkeypatch.setattr(code_runner.subprocess, "Popen", no_docker)
    response = TestClient(app).post("/api/execute", json={"code": "print(1)"})
    assert response.status_code == 503
    assert launched == ["docker"]


def test_docker_backend_stays_enabled_in_production(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("EXECUTION_BACKEND", "docker")
    assert config.Settings().code_execution_enabled


def test_result_files_that_are_links_are_not_followed(tmp_path):
    secret = tmp_path / "secret"
    secret.write_text("server secret")
    with Workspace() as ws:
        try:
            os.symlink(secret, os.path.join(ws.work, "results.jsonl"))
        except OSError:
            pytest.skip("creating symlinks needs extra rights on this machine")
        assert ws.read("results.jsonl") == ""


# ── Against a real Docker daemon ──────────────────────────────────

docker_only = pytest.mark.skipif(
    os.environ.get("EXECUTION_BACKEND") != "docker" or not shutil.which("docker"),
    reason="needs Docker and EXECUTION_BACKEND=docker",
)


@docker_only
def test_no_network():
    code = "import socket; socket.create_connection(('1.1.1.1', 53), timeout=3)"
    assert "unreachable" in run_code(code, "python").stderr.lower()


@docker_only
def test_host_files_are_invisible(tmp_path):
    secret = tmp_path / "secret"
    secret.write_text("server secret")
    result = run_code(f"print(open({str(secret)!r}).read())", "python")
    assert result.exit_code != 0 and "server secret" not in result.stdout


@docker_only
def test_filesystem_is_read_only_and_user_is_not_root():
    assert run_code("open('/etc/x', 'w')", "python").exit_code != 0
    assert run_code("import os; print(os.getuid())", "python").stdout != "0"


@docker_only
@pytest.mark.parametrize("language, code", [
    ("javascript", "console.log(6 * 7)"),
    ("cpp", "#include <iostream>\nint main() { std::cout << 42; }"),
    ("java", "public class Main { public static void main(String[] a) { System.out.print(42); } }"),
])
def test_other_languages_run_in_containers(language, code):
    result = run_code(code, language)
    assert (result.exit_code, result.stdout) == (0, "42"), result.stderr


@docker_only
def test_timed_out_containers_are_removed():
    assert run_code("while True: pass", "python").timed_out
    running = subprocess.run(
        ["docker", "ps", "--quiet", "--filter", "name=socratic-"], capture_output=True, text=True,
    )
    assert running.stdout.strip() == ""


@docker_only
@pytest.mark.parametrize("target", ["{secret}", "../io/stdout", "/etc/passwd"])
def test_a_link_planted_by_a_container_is_never_read(tmp_path, target):
    secret = tmp_path / "secret"
    secret.write_text("server secret")
    target = target.format(secret=secret.as_posix())
    with Workspace() as ws:
        run = execute("python", ["-c", f"import os; os.symlink({target!r}, 'results.jsonl'); print('made')"], ws)
        # Linux hosts allow the link; Docker Desktop on Windows refuses to create it
        assert run.stdout == "made" or "Operation not permitted" in run.stderr, run.stderr
        assert ws.read("results.jsonl") == ""
    assert secret.read_text() == "server secret"   # cleanup didn't follow it either


@docker_only
def test_memory_bomb_is_stopped():
    assert run_code("x = bytearray(2_000_000_000); print(len(x))", "python").exit_code != 0


@docker_only
def test_process_bomb_is_capped():
    code = """
import subprocess, sys
started = []
try:
    for _ in range(500):
        started.append(subprocess.Popen(['sleep', '5']))
except OSError:
    pass
print(len(started))
"""
    result = run_code(code, "python")
    assert int(result.stdout or 0) < 128, result.stdout + result.stderr
