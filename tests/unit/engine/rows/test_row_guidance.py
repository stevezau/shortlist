"""A row's AI instructions decide its pool and recipe only when it uses AI web search (#138)."""

from __future__ import annotations

from shortlist.engine.models import RowSpec
from shortlist.engine.picking.web_guidance import BUILTIN, AiInstructions
from shortlist.engine.rows.cadence import row_recipe
from tests.unit.engine.picking.candidates_support import NativeCurator
from tests.unit.engine.taste_support import make_policy


class TestNothingChangesWithoutInstructions:
    def test_the_recipe_is_the_one_stored_before_instructions_existed(self):
        """Captured from the code before #138. A stored recipe that no longer matches rebuilds the row, so a
        drift here would rebuild every AI web search row on every server the night this ships."""
        policy = make_policy(sources=["tmdb_similar", "llm_web"])
        plain = RowSpec(slug="plain", name_template="Plain", size=5)
        assert row_recipe(policy, plain) == "both||llm_web,tmdb_similar|0.0|0.0|False|False|10|1|popular"

    def test_instructions_on_a_row_without_ai_web_search_change_nothing(self):
        policy = make_policy(sources=["tmdb_similar"])
        plain = RowSpec(slug="r", name_template="R", size=5)
        told = RowSpec(slug="r", name_template="R", size=5, ai_instructions=AiInstructions("own", "Any decade."))
        assert row_recipe(policy, told) == row_recipe(policy, plain)
        assert policy.pool_key(told) == policy.pool_key(plain)


class TestInstructionsSplitTheirRow:
    def test_two_rows_that_differ_only_in_instructions_get_separate_pools(self):
        policy = make_policy(sources=["tmdb_similar", "llm_web"])
        a = RowSpec(slug="a", name_template="A", size=5)
        b = RowSpec(slug="b", name_template="B", size=5, ai_instructions=AiInstructions("add", "No kids films."))
        assert policy.pool_key(a) != policy.pool_key(b)

    def test_changing_a_rows_instructions_changes_its_recipe(self):
        policy = make_policy(sources=["llm_web"])
        one = RowSpec(slug="r", name_template="R", size=5, ai_instructions=AiInstructions("add", "One."))
        two = RowSpec(slug="r", name_template="R", size=5, ai_instructions=AiInstructions("add", "Two."))
        assert row_recipe(policy, one) != row_recipe(policy, two)
        assert row_recipe(policy, one).endswith("guide=" + policy.effective_guidance(one).fingerprint())

    def test_server_wide_text_changes_every_ai_web_search_rows_recipe(self):
        plain = RowSpec(slug="r", name_template="R", size=5)
        assert row_recipe(
            make_policy(sources=["llm_web"], cfg_overrides={"web_instructions": "Favour classics."}), plain
        ) != (row_recipe(make_policy(sources=["llm_web"]), plain))


class TestTheRowsGuidanceReachesItsGather:
    def test_a_rows_instructions_are_what_its_web_search_is_handed(self):
        """The wiring from a row to its gather: `pools_for` -> `_gather_pool` -> `gather_candidates`. Drop
        any link and the row's search silently runs on the built-in prompt."""
        curator = NativeCurator()
        policy = make_policy(sources=["llm_web"], cfg_overrides={"web_search_provider": "native"}, curator=curator)
        spec = RowSpec(slug="r", name_template="R", size=5, ai_instructions=AiInstructions("add", "No kids films."))
        policy.specs = [spec]

        policy.pools_for(spec)

        assert not policy.effective_guidance(spec).is_builtin
        assert [call["guidance"] for call in curator.calls] == [policy.effective_guidance(spec)]
        assert curator.complete_calls == 0, "native search never asks for a plain completion"


class TestARowsRecentReleasesReachesTheProvidersSearch:
    """The provider's own search is asked for release years too, from the row's Recent releases."""

    def _policy(self, backend: str = "native"):
        return make_policy(sources=["llm_web"], cfg_overrides={"web_search_provider": backend, "recency": 0.5})

    def test_a_row_at_the_default_setting_sends_what_it_always_sent(self):
        assert self._policy().effective_guidance(RowSpec(slug="r", name_template="R", size=5)) == BUILTIN

    def test_rows_that_lean_differently_search_apart_and_the_same_lean_shares(self):
        policy = self._policy()
        default = RowSpec(slug="a", name_template="A", size=5)
        older = RowSpec(slug="b", name_template="B", size=5, recency=-0.5)
        older_still = RowSpec(slug="c", name_template="C", size=5, recency=-1.0)

        assert policy.effective_guidance(older).lean == "older"
        assert policy.pool_key(default) != policy.pool_key(older)
        assert policy.pool_key(older) == policy.pool_key(older_still)

    def test_an_external_search_backend_names_no_release_years_so_rows_keep_sharing(self):
        policy = self._policy("searxng")
        default = RowSpec(slug="a", name_template="A", size=5)
        older = RowSpec(slug="b", name_template="B", size=5, recency=-0.5)

        assert policy.effective_guidance(older) == BUILTIN
        assert policy.pool_key(default) == policy.pool_key(older)
