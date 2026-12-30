"""Deterministic figure checks (plan M8.6): one test per finding code, plus the flowchart structure rules (M8.5)."""

import pytest

from app import figure_checks, figure_spec
from app.discipline import KNOWN_FIGURE_RULES, figure_rules
from app.fulltext import FullText

PAPER = "Trust predicts collaboration among partners. Sample was 900 firms."


def _paper():
    return FullText(text=PAPER, pages=(), sections=(), empty_pages=(), sha256="0" * 64)


def _node(node_id, role, label=None, quote="Trust predicts collaboration"):
    return {"id": node_id, "label": label or node_id.title(), "role": role,
            "evidence": [{"quote": quote, "section": None}]}


def _edge(source, target, kind="direct", label="", quote="Trust predicts collaboration"):
    return {"from": source, "to": target, "kind": kind, "label": label,
            "evidence": [{"quote": quote, "section": None}]}


def _findings(spec, kind=figure_spec.CONCEPTUAL_FRAMEWORK):
    return {(f.code, f.element_id): f for f in figure_checks.check_figure(spec, _paper(), kind)}


def _flow(nodes, edges):
    return {"nodes": nodes, "edges": edges}


def test_a_clean_framework_whose_quotes_all_appear_in_the_paper_has_no_findings():
    spec = {"nodes": [_node("trust", "independent"), _node("collab", "dependent")],
            "edges": [_edge("trust", "collab", label="predicts")]}
    assert figure_checks.check_figure(spec, _paper(), figure_spec.CONCEPTUAL_FRAMEWORK) == []


def test_a_quote_that_is_not_in_the_paper_is_an_error_on_its_element():
    spec = {"nodes": [_node("trust", "independent", quote="Income was measured yearly"),
                      _node("collab", "dependent")],
            "edges": [_edge("trust", "collab")]}
    finding = _findings(spec)[("quote_not_found", "trust")]
    assert finding.severity == figure_checks.ERROR


def test_an_edge_to_a_node_that_is_not_in_the_figure_is_a_dangling_edge_error():
    spec = {"nodes": [_node("trust", "independent"), _node("collab", "dependent")],
            "edges": [_edge("trust", "collab"), _edge("trust", "ghost")]}
    finding = _findings(spec)[("dangling_edge", "trust->ghost")]
    assert finding.severity == figure_checks.ERROR


def test_a_node_no_edge_touches_is_an_orphan_warning_not_an_error():
    spec = {"nodes": [_node("trust", "independent"), _node("collab", "dependent"), _node("lonely", "control")],
            "edges": [_edge("trust", "collab")]}
    finding = _findings(spec)[("orphan_node", "lonely")]
    assert finding.severity == figure_checks.WARNING


def test_a_mediation_edge_with_no_mediator_node_is_an_error_on_that_edge():
    spec = {"nodes": [_node("trust", "independent"), _node("collab", "dependent")],
            "edges": [_edge("trust", "collab", kind="mediation")]}
    finding = _findings(spec)[("mediation_without_via", "trust->collab")]
    assert finding.severity == figure_checks.ERROR


def test_a_mediation_edge_is_accepted_once_the_figure_has_a_mediator_node():
    spec = {"nodes": [_node("trust", "independent"), _node("norms", "mediator"), _node("collab", "dependent")],
            "edges": [_edge("trust", "norms"), _edge("norms", "collab", kind="mediation")]}
    assert not any(code == "mediation_without_via" for code, _ in _findings(spec))


def test_a_label_over_the_readable_length_is_a_warning_on_its_node():
    long_label = "x" * (figure_checks.READABLE_NODE_LABEL + 1)
    spec = {"nodes": [_node("trust", "independent", label=long_label), _node("collab", "dependent")],
            "edges": [_edge("trust", "collab")]}
    finding = _findings(spec)[("label_too_long", "trust")]
    assert finding.severity == figure_checks.WARNING


def test_a_flowchart_with_two_start_nodes_names_each_start_as_an_error():
    spec = _flow(
        [_node("s1", "start"), _node("s2", "start"), _node("end", "end")],
        [_edge("s1", "end", kind="sequence"), _edge("s2", "end", kind="sequence")],
    )
    found = _findings(spec, figure_spec.METHODOLOGY_FLOWCHART)
    assert found[("multiple_starts", "s1")].severity == figure_checks.ERROR
    assert found[("multiple_starts", "s2")].severity == figure_checks.ERROR


@pytest.mark.parametrize(
    "nodes,edge,code",
    [
        pytest.param([("p", "process"), ("end", "end")], ("p", "end"), "no_start", id="no-start-node"),
        pytest.param([("s", "start"), ("p", "process")], ("s", "p"), "no_end", id="no-end-node"),
    ],
)
def test_a_flowchart_missing_its_start_or_end_node_is_an_error_without_an_element(nodes, edge, code):
    spec = _flow([_node(*node) for node in nodes], [_edge(*edge, kind="sequence")])
    assert (code, None) in _findings(spec, figure_spec.METHODOLOGY_FLOWCHART)


def test_a_flowchart_node_that_cannot_be_reached_from_the_start_is_an_error_on_that_node():
    spec = _flow(
        [_node("s", "start"), _node("end", "end"), _node("stray", "process")],
        [_edge("s", "end", kind="sequence"), _edge("stray", "end", kind="sequence")],
    )
    assert _findings(spec, figure_spec.METHODOLOGY_FLOWCHART)[("unreachable_node", "stray")].severity == figure_checks.ERROR


def test_a_well_formed_flowchart_has_no_structural_errors():
    spec = _flow(
        [_node("s", "start"), _node("p", "process"), _node("end", "end")],
        [_edge("s", "p", kind="sequence"), _edge("p", "end", kind="sequence")],
    )
    assert figure_checks.structural_errors(
        figure_checks.check_figure(spec, _paper(), figure_spec.METHODOLOGY_FLOWCHART)
    ) == []


def test_a_long_label_on_a_flowchart_step_is_a_warning_and_not_a_structural_error():
    long_label = "x" * (figure_checks.READABLE_NODE_LABEL + 1)
    spec = _flow(
        [_node("s", "start"), _node("p", "process", label=long_label), _node("end", "end")],
        [_edge("s", "p", kind="sequence"), _edge("p", "end", kind="sequence")],
    )
    assert figure_checks.structural_errors(
        figure_checks.check_figure(spec, _paper(), figure_spec.METHODOLOGY_FLOWCHART)
    ) == []


# Discipline rules (plan M8.16)

def _discipline_findings(discipline, spec, kind=figure_spec.CONCEPTUAL_FRAMEWORK):
    found = figure_checks.check_figure(spec, _paper(), kind, figure_rules(discipline))
    assert all(f.severity == figure_checks.WARNING for f in found)
    return [(f.code, f.element_id) for f in found]


def _mediated(*labels):
    direct, mediation = labels
    return {"nodes": [_node("trust", "independent"), _node("norms", "mediator"), _node("collab", "dependent")],
            "edges": [_edge("trust", "norms", label=direct), _edge("norms", "collab", kind="mediation", label=mediation)]}


def test_the_same_figure_gets_different_findings_under_two_disciplines():
    spec = _mediated("H1", "H2")

    assert _discipline_findings("psychology", spec) == [("indirect_effect_unlabelled", "norms->collab")]
    assert _discipline_findings("management", spec) == []
    unnumbered = _mediated("", "Indirect effect")
    assert _discipline_findings("psychology", unnumbered) == []
    assert _discipline_findings("management", unnumbered) == [
        ("hypothesis_not_numbered", "trust->norms"), ("hypothesis_not_numbered", "norms->collab"),
    ]


@pytest.mark.parametrize("discipline", [None, "economics"], ids=["no-discipline", "no-figures-table"])
def test_a_discipline_without_figure_rules_runs_no_extra_checks(discipline):
    assert _discipline_findings(discipline, _mediated("", "")) == []


@pytest.mark.parametrize(
    "labels, expected",
    [(("H1a", "H1b: helps"), []), (("H2", "H1"), []), (("H1", "H1"), []), (("H1", "H3"), [("hypothesis_numbers_skip", None)]),
     (("H2", "H2"), [("hypothesis_numbers_skip", None)]), (("H01", "H1"), [("hypothesis_not_numbered", "trust->norms")]),
     (("H1", "Hope"), [("hypothesis_not_numbered", "norms->collab")])],
    ids=["letters", "any-order", "shared", "gap", "starts-at-two", "leading-zero", "not-a-number"],
)
def test_management_hypotheses_run_from_h1_without_gaps(labels, expected):
    assert _discipline_findings("management", _mediated(*labels)) == expected


def test_an_edge_from_a_control_variable_is_not_a_hypothesis_and_flowcharts_have_none():
    spec = {"nodes": [_node("trust", "independent"), _node("size", "control"), _node("collab", "dependent")],
            "edges": [_edge("trust", "collab", label="H1"), _edge("size", "collab")]}
    flow = _flow([_node("s", "start"), _node("end", "end")], [_edge("s", "end", kind="sequence")])

    assert _discipline_findings("management", spec) == []
    assert _discipline_findings("management", flow, figure_spec.METHODOLOGY_FLOWCHART) == []


def test_every_rule_a_profile_may_name_is_implemented():
    assert set(figure_checks.DISCIPLINE_RULES) == KNOWN_FIGURE_RULES
