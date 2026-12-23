import re

from fixtures.builders import build_recorded_run, make_run, make_step


def test_recorded_run_is_deterministic() -> None:
    assert build_recorded_run(5) == build_recorded_run(5)


def test_steps_are_numbered_from_one_in_order() -> None:
    rec = build_recorded_run(20)
    assert [s.step_index for s in rec.steps] == list(range(1, 21))
    assert {s.run_id for s in rec.steps} == {rec.run.run_id}
    assert len({s.step_id for s in rec.steps}) == 20


def test_token_totals_equal_step_sums() -> None:
    rec = build_recorded_run(7)
    assert rec.run.total_input_tokens == sum(s.input_tokens for s in rec.steps)
    assert rec.run.total_output_tokens == sum(s.output_tokens for s in rec.steps)


def test_hashes_are_well_formed() -> None:
    rec = build_recorded_run(3)
    assert re.fullmatch(r"[0-9a-f]{40}", rec.run.initial_tree_sha)
    for s in rec.steps:
        assert re.fullmatch(r"[0-9a-f]{64}", s.prompt_messages_hash)
        assert re.fullmatch(r"[0-9a-f]{40}", s.post_state_sha)


def test_unchanged_steps_carry_the_previous_state_forward() -> None:
    rec = build_recorded_run(5, unchanged_steps=frozenset({1, 3}))
    shas = [s.post_state_sha for s in rec.steps]
    assert shas[0] == rec.run.initial_tree_sha
    assert shas[2] == shas[1]
    assert len({shas[1], shas[3], shas[4]}) == 3
    assert rec.steps[2].tool_name == "read_file"


def test_overrides_apply() -> None:
    assert make_run(final_status="INTERRUPTED").final_status == "INTERRUPTED"
    assert make_step("r", 2, latency_ms=7).latency_ms == 7
    assert build_recorded_run(1, status="PASS").run.final_status == "PASS"


def test_action_payloads_match_the_schema_action_shape() -> None:
    from agent_bisect.schema import validate
    from fixtures.schema_examples_loader import golden_with_bad_action

    for step in build_recorded_run(3, unchanged_steps=frozenset({2})).steps:
        validate("golden", golden_with_bad_action(step.action_payload))
