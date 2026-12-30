import pytest

from app import qual_coding as qc


def _book():
    return qc.new_codebook({"trust": "belief in others", "cost": "perceived cost"})


def test_accept_adds_a_logged_code():
    state = qc.accept(_book(), "fear", "anxiety about outcome", actor="coder1")
    assert state["codes"]["fear"] == "anxiety about outcome"
    assert state["log"][-1] == {"op": "accept", "code": "fear", "actor": "coder1"}


def test_accept_refuses_duplicates_unnamed_actor_and_empty_definition():
    with pytest.raises(ValueError):
        qc.accept(_book(), "trust", "again", actor="coder1")
    with pytest.raises(ValueError):
        qc.accept(_book(), "fear", "x", actor="  ")
    with pytest.raises(ValueError):
        qc.accept(_book(), "fear", "   ", actor="coder1")

def test_rename_keeps_old_label_resolvable():
    state = qc.rename(_book(), "trust", "institutional trust", actor="coder1")
    assert "trust" not in state["codes"]
    assert qc.resolve(state, "trust") == "institutional trust"
    assert state["log"][-1]["op"] == "rename"


def test_merge_moves_labels_and_logs_the_target():
    state = qc.merge(_book(), "cost", "trust", actor="coder2")
    assert "cost" not in state["codes"]
    assert qc.resolve(state, "cost") == "trust"
    assert state["log"][-1] == {"op": "merge", "from": "cost", "into": "trust", "definition": "perceived cost",
                                "actor": "coder2"}


def test_merge_logs_the_dropped_definition_so_nothing_is_lost_silently():
    # review defect (10): the source's definition was deleted and only its name was logged
    state = qc.merge(_book(), "cost", "trust", actor="coder2")
    entry = state["log"][-1]
    assert entry["definition"] == "perceived cost"
    assert entry["from"] == "cost" and entry["into"] == "trust"


def test_merge_refuses_self_unknown_and_missing_actor():
    with pytest.raises(ValueError):
        qc.merge(_book(), "trust", "trust", actor="c")
    with pytest.raises(ValueError):
        qc.merge(_book(), "nope", "trust", actor="c")
    with pytest.raises(ValueError):
        qc.merge(_book(), "cost", "trust", actor="")

def test_a_merged_away_name_cannot_be_reused_by_accept_or_rename():
    state = qc.merge(_book(), "cost", "trust", actor="c")
    with pytest.raises(ValueError):
        qc.accept(state, "cost", "again", actor="c")
    with pytest.raises(ValueError):
        qc.rename(state, "trust", "cost", actor="c")


def test_rename_refuses_a_name_already_in_use_by_another_code():
    with pytest.raises(ValueError):
        qc.rename(_book(), "trust", "cost", actor="c")


def test_merge_refuses_an_unknown_target_even_when_the_source_exists():
    with pytest.raises(ValueError):
        qc.merge(_book(), "cost", "ghost", actor="c")


def test_resolve_follows_chains_and_refuses_unknown_labels():
    state = qc.rename(_book(), "trust", "t2", actor="c")
    state = qc.merge(state, "t2", "cost", actor="c")
    assert qc.resolve(state, "trust") == "cost"
    with pytest.raises(ValueError):
        qc.resolve(state, "ghost")


@pytest.mark.parametrize(
    "first,second,kappa",
    [
        pytest.param(["a", "b", "a"], ["a", "b", "a"], 1.0, id="perfect-agreement-is-one"),
        # observed 3/4; marginals a: 2 and 2 -> expected (2*2 + 2*2)/16 = 0.5
        # kappa = (0.75 - 0.5) / (1 - 0.5) = 0.5
        pytest.param(["a", "a", "b", "b"], ["a", "a", "b", "a"], 0.5, id="partial-agreement-three-of-four"),
    ],
)
def test_kappa_matches_the_hand_computed_value(first, second, kappa):
    assert qc.cohen_kappa(first, second) == pytest.approx(kappa)


def test_kappa_single_category_is_undefined():
    assert qc.cohen_kappa(["x", "x"], ["x", "x"]) is None


def test_kappa_input_checks():
    with pytest.raises(ValueError):
        qc.cohen_kappa(["a"], ["a", "b"])
    with pytest.raises(ValueError):
        qc.cohen_kappa([], [])
