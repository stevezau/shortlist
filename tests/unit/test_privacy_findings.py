"""Stored privacy findings are keyed by Plex account id; runs recorded before that are keyed by name."""

from shortlist.server.run_measurements import findings_by_username, privacy_findings

SAME_NAME = {"11": {"username": "avery", "found": [1, 2]}, "12": {"username": "avery", "found": [3]}}


def test_two_accounts_sharing_a_name_are_two_findings():
    assert [(f.account_id, f.found) for f in privacy_findings(SAME_NAME)] == [(11, [1, 2]), (12, [3])]
    assert findings_by_username(SAME_NAME) == {"avery": [1, 2, 3]}


def test_a_run_recorded_by_name_is_still_read():
    assert [tuple(f) for f in privacy_findings({"kid": [5], "lisa": "label has &"})] == [
        (None, "kid", [5]),
        (None, "lisa", "label has &"),
    ]
    assert privacy_findings(None) == []
