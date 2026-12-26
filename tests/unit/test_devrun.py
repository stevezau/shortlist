"""scripts/devrun.sh refuses a config directory that a running container mounts, however it was mounted."""

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[2] / "scripts" / "devrun.sh"
STARTED = "app started"


def _fake(path: Path, body: str) -> None:
    path.write_text(f"#!/usr/bin/env bash\n{body}")
    path.chmod(0o755)


@pytest.fixture
def sandbox(tmp_path: Path) -> Path:
    (tmp_path / "bin").mkdir()
    (tmp_path / "config").mkdir()
    _fake(tmp_path / "python", f"echo '{STARTED}'\n")
    return tmp_path


def _docker(sandbox: Path, *, binds: str = "", mounts: str = "", fails: str = "") -> None:
    """A `docker` with one running container, answering `inspect` by the field the format asks for."""
    _fake(
        sandbox / "bin" / "docker",
        f'[[ "$1" == "{fails}" ]] && {{ echo "permission denied" >&2; exit 1; }}\n'
        'if [[ "$1" == ps ]]; then echo live; exit 0; fi\n'
        f'case "$*" in\n  *.HostConfig.Binds*) echo "{binds}" ;;\n  *.Mounts*) echo "{mounts}" ;;\nesac\n',
    )


def _devrun(sandbox: Path, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(SCRIPT)],
        env={
            **os.environ,
            "PATH": f"{sandbox / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "PYTHON": str(sandbox / "python"),
            "SHORTLIST_CONFIG": str(sandbox / "config"),
            **env,
        },
        capture_output=True,
        text=True,
    )


def _refused(result: subprocess.CompletedProcess[str]) -> bool:
    return result.returncode != 0 and STARTED not in result.stdout


def test_a_config_mounted_any_way_is_refused(sandbox: Path):
    # `--mount` and named volumes show only under .Mounts, never under .HostConfig.Binds.
    _docker(sandbox, mounts=str(sandbox / "config"))

    result = _devrun(sandbox)

    assert _refused(result)
    assert "already mounts" in result.stderr


def test_a_config_reached_through_a_symlink_is_refused(sandbox: Path):
    (sandbox / "link").symlink_to(sandbox / "config")
    _docker(sandbox, binds=f"{sandbox / 'link'}:/config", mounts=str(sandbox / "link"))

    assert _refused(_devrun(sandbox))


@pytest.mark.parametrize("command", ["ps", "inspect"])
def test_a_docker_that_cannot_be_asked_is_refused_and_names_the_override(sandbox: Path, command: str):
    _docker(sandbox, fails=command)

    result = _devrun(sandbox)

    assert _refused(result)
    assert "SHORTLIST_SKIP_DOCKER_CHECK=1" in result.stderr


def test_the_override_starts_without_asking_docker(sandbox: Path):
    _docker(sandbox, fails="ps")

    assert STARTED in _devrun(sandbox, SHORTLIST_SKIP_DOCKER_CHECK="1").stdout


def test_a_container_mounting_something_else_does_not_stop_the_start(sandbox: Path):
    _docker(sandbox, mounts=str(sandbox / "elsewhere"))

    result = _devrun(sandbox)

    assert result.returncode == 0, result.stderr
    assert STARTED in result.stdout
