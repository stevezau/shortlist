"""The weekly audit is the only thing that reports a known vulnerability in a transitive pin of the image."""

from pathlib import Path

import yaml

ROOT = Path(__file__).parents[2]


def test_the_lock_is_audited_on_a_schedule_and_by_hand_but_not_on_pull_requests():
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "dependency-audit.yml").read_text())
    # YAML 1.1 reads the bare key `on` as True.
    triggers = workflow[True]
    runs = [step.get("run", "") for step in workflow["jobs"]["audit"]["steps"]]

    assert set(triggers) == {"schedule", "workflow_dispatch"}
    assert any(run.startswith("pip-audit -r requirements.lock --no-deps --disable-pip") for run in runs)
