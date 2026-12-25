"""What the workflows publish or promise to people: the Docker Hub description and the stale-issue timing."""

import importlib.util
from pathlib import Path

import yaml

ROOT = Path(__file__).parents[2]


def _load(name: str) -> dict:
    data = yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text())
    # YAML 1.1 reads the bare key `on` as True.
    data["on"] = data.pop(True, data.get("on"))
    return data


def _check_prose():
    spec = importlib.util.spec_from_file_location("check_prose_public", ROOT / "scripts" / "check_prose.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_docker_hub_short_description_follows_the_writing_rules_and_fits():
    (step,) = [
        s for s in _load("dockerhub.yml")["jobs"]["description"]["steps"] if "short-description" in s.get("with", {})
    ]
    text = step["with"]["short-description"]
    prose = _check_prose()

    assert not prose.DASH.search(text)
    assert not prose.PADDING.search(text)
    assert len(text) <= 100, "Docker Hub's limit"


def test_stale_runs_daily_so_its_day_counts_hold():
    # The docs promise a close three weeks after the question. A weekly run stretched that to as much as five.
    (schedule,) = _load("stale.yml")["on"]["schedule"]

    assert schedule["cron"].split()[2:] == ["*", "*", "*"]
