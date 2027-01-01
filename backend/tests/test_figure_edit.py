"""Changing a figure by typed instruction (plan M8.11): the request is refused on a stale base, the change is stored as a
pending suggestion only when it passes the checks, and "ask again" continues from that suggestion."""

import copy
import json
import uuid

import pytest

from app.config import get_settings
from app.database import SessionLocal
from app.models import Figure, Task, TaskStatus, UploadedDocument, utcnow
from app.task_runner import run_one_task
from tests.api_helpers import insert_source
from tests.test_figure_correct_task import DANGLING, SPEC, _audit, _correct_project, _figure, _reply, _upload

RENAMED = copy.deepcopy(SPEC)
RENAMED["nodes"][0]["label"] = "Interpersonal trust"


@pytest.fixture(autouse=True)
def _scratch_object_store_and_flag(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "object_storage_root", str(tmp_path / "objects"))
    monkeypatch.setattr(get_settings(), "research_figures_enabled", True)


def _editable(email, spec=SPEC, **options):
    client, pid = _correct_project(email, **options)
    return client, pid, _figure(pid, _upload(client, pid), spec)


def _ask(client, pid, figure_id, instruction="Rename Trust to Interpersonal trust", base=1):
    return client.post(
        f"/api/projects/{pid}/figures/{figure_id}/edit-requests", json={"base_version": base, "instruction": instruction}
    )


def _edited(client, pid, figure_id, **request):
    """The task after a request was queued and run."""
    response = _ask(client, pid, figure_id, **request)
    assert response.status_code == 202, response.text
    task_id = uuid.UUID(response.json()["task_id"])
    run_one_task(task_id=task_id)
    with SessionLocal() as db:
        return db.get(Task, task_id)


def _suggestions(client, pid, **params):
    return client.get(f"/api/projects/{pid}/suggestions", params={"target_kind": "figure", "show_discarded": True, **params}).json()


def _save(client, pid, figure_id, spec):
    response = client.post(f"/api/projects/{pid}/figures/{figure_id}/versions", json={"spec": spec})
    assert response.status_code == 201, response.text
    return response.json()


def test_renaming_a_node_proposes_a_change_to_that_label_only(fake_llm):
    client, pid, figure_id = _editable("fe-rename@example.com")
    _reply(fake_llm, RENAMED)

    task = _edited(client, pid, figure_id)

    assert task.status == TaskStatus.completed and "instruction" not in task.payload
    [suggestion] = _suggestions(client, pid)
    assert (suggestion["state"], suggestion["action"], suggestion["guidance"]) == ("pending", "edit", "Rename Trust to Interpersonal trust")
    assert suggestion["prompt_version"].startswith("figure_edit@1") and suggestion["can_ask_again"] is True
    url = f"/api/projects/{pid}/figures/{figure_id}"
    proposal = client.get(f"{url}/suggestions/{suggestion['id']}").json()
    assert proposal["base_number"] == 1 and proposal["proposed"] == RENAMED
    assert proposal["diff"] == {
        "added_nodes": [], "removed_nodes": [], "changed_nodes": ["trust"], "added_edges": [], "removed_edges": [],
    }
    assert len(client.get(url).json()["versions"]) == 1
    prompt = json.loads(fake_llm.requests[0].content)["messages"][-1]["content"]
    assert "<<<RESEARCHER GUIDANCE id=" in prompt and "<<<SOURCE id=" in prompt


def test_an_edit_of_an_older_version_is_refused_and_queues_nothing(fake_llm):
    client, pid, figure_id = _editable("fe-stale@example.com")
    _save(client, pid, figure_id, RENAMED)

    refused = _ask(client, pid, figure_id, base=1)

    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "stale_base_version"
    assert _ask(client, pid, figure_id, base=3).json()["detail"]["code"] == "stale_base_version"
    assert _audit(pid, "ai.requested") == []


@pytest.mark.parametrize("while_answering", [False, True], ids=["before-the-call", "during-the-call"])
def test_an_edit_overtaken_by_a_saved_version_stores_nothing(fake_llm, while_answering):
    client, pid, figure_id = _editable(f"fe-overtaken-{while_answering}@example.com")

    def answer(_request):
        if while_answering:
            _save(client, pid, figure_id, DANGLING)
        return {"choices": [{"message": {"content": json.dumps(RENAMED)}}]}

    fake_llm.handler = answer
    task_id = uuid.UUID(_ask(client, pid, figure_id).json()["task_id"])
    if not while_answering:
        _save(client, pid, figure_id, DANGLING)
    run_one_task(task_id=task_id)

    assert len(fake_llm.requests) == int(while_answering)
    assert _suggestions(client, pid) == []
    assert [event["code"] for event in _audit(pid, "ai.failed")] == ["stale_base_version"]
    task = client.get(f"/api/projects/{pid}/figures/{figure_id}").json()["task"]
    assert (task["action"], task["status"], task["failure_code"]) == ("edit", "failed", "stale_base_version")


def _unsupported():
    spec = copy.deepcopy(SPEC)
    spec["nodes"][0]["evidence"][0]["quote"] = "Trust destroys collaboration"
    return spec


@pytest.mark.parametrize(
    "reply, code", [(DANGLING, "edit_invalid"), (_unsupported(), "unsupported_element"), (SPEC, "edit_no_change")],
    ids=["has-errors", "invented-quote", "unchanged"],
)
def test_a_change_that_fails_the_checks_or_changes_nothing_is_not_proposed(fake_llm, reply, code):
    client, pid, figure_id = _editable(f"fe-refused-{code}@example.com")
    _reply(fake_llm, reply)

    task = _edited(client, pid, figure_id)

    assert task.status == TaskStatus.failed and "instruction" not in task.payload
    assert _suggestions(client, pid) == []
    assert [event["code"] for event in _audit(pid, "ai.failed")] == [code]


def test_asking_again_changes_the_proposal_itself_and_the_thread_is_listed_by_parent(fake_llm):
    client, pid, figure_id = _editable("fe-thread@example.com")
    _reply(fake_llm, RENAMED)
    _edited(client, pid, figure_id)
    [first] = _suggestions(client, pid)
    both = copy.deepcopy(RENAMED)
    both["edges"][0]["label"] = "increases"
    _reply(fake_llm, both)

    response = client.post(f"/api/projects/{pid}/suggestions/{first['id']}/ask-again", json={"guidance": "Call the link 'increases'"})

    assert response.status_code == 201, response.text
    second = response.json()
    assert "Interpersonal trust" in json.loads(fake_llm.requests[-1].content)["messages"][-1]["content"]
    assert [(row["id"], row["parent_id"], row["state"]) for row in _suggestions(client, pid, parent_id=first["id"])] == [
        (second["id"], first["id"], "pending")
    ]
    assert {row["id"]: row["state"] for row in _suggestions(client, pid)}[first["id"]] == "superseded"
    proposal = client.get(f"/api/projects/{pid}/figures/{figure_id}/suggestions/{second['id']}").json()
    assert proposal["base_number"] == 1 and proposal["diff"]["changed_nodes"] == ["trust"]
    assert proposal["diff"]["added_edges"] == ["trust -> collab [direct] increases"]


def test_asking_again_after_a_newer_version_leaves_the_proposal_pending_and_records_the_refusal(fake_llm):
    client, pid, figure_id = _editable("fe-thread-stale@example.com")
    _reply(fake_llm, RENAMED)
    _edited(client, pid, figure_id)
    [first] = _suggestions(client, pid)
    _save(client, pid, figure_id, DANGLING)
    sent = len(fake_llm.requests)

    refused = client.post(f"/api/projects/{pid}/suggestions/{first['id']}/ask-again", json={"guidance": "Shorter"})

    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "stale_base_version"
    assert len(fake_llm.requests) == sent
    assert [(row["id"], row["state"]) for row in _suggestions(client, pid)] == [(first["id"], "pending")]
    [failed] = _audit(pid, "ai.failed")
    assert (failed["action"], failed["code"]) == ("ask_again", "stale_base_version")


def test_a_first_draft_can_be_changed_before_anyone_accepts_it(fake_llm):
    client, pid = _correct_project("fe-draft@example.com")
    upload_id = _upload(client, pid)
    created = client.post(f"/api/projects/{pid}/figures", json={"uploaded_document_id": upload_id, "kind": "conceptual_framework"}).json()
    _reply(fake_llm, SPEC)
    run_one_task(task_id=uuid.UUID(created["task_id"]))
    [draft] = _suggestions(client, pid)
    _reply(fake_llm, RENAMED)

    again = client.post(f"/api/projects/{pid}/suggestions/{draft['id']}/ask-again", json={"guidance": "Say interpersonal trust"})

    assert again.status_code == 201, again.text
    assert json.loads(again.json()["content"]) == RENAMED
    assert _ask(client, pid, created["figure_id"]).json()["detail"]["code"] == "stale_base_version"  # nothing accepted to change yet


def test_a_change_keeps_the_sources_a_person_cited_and_does_not_show_them_to_the_model(fake_llm):
    client, pid = _correct_project("fe-sources@example.com")
    source_id = insert_source(pid, title="Cited paper", metadata_verified=True)
    cited = copy.deepcopy(SPEC)
    cited["nodes"][0]["source_ids"] = [source_id]
    figure_id = _figure(pid, _upload(client, pid), cited)
    _reply(fake_llm, RENAMED)

    _edited(client, pid, figure_id)

    [suggestion] = _suggestions(client, pid)
    assert json.loads(suggestion["content"])["nodes"][0]["source_ids"] == [source_id]
    assert source_id not in fake_llm.requests[0].content.decode()


@pytest.mark.parametrize("instruction, status", [("", 422), ("   ", 422), ("x" * 2001, 422), ("x" * 2000, 202)], ids=["empty", "blank", "too-long", "longest"])
def test_an_edit_request_needs_an_instruction_of_at_most_2000_characters(fake_llm, instruction, status):
    client, pid, figure_id = _editable(f"fe-length-{len(instruction)}@example.com")
    assert _ask(client, pid, figure_id, instruction=instruction).status_code == status


def test_an_edit_is_refused_when_ai_is_off_the_figure_is_locked_or_the_document_is_withdrawn(fake_llm):
    client, pid, figure_id = _editable("fe-off@example.com", ai="off")
    assert _ask(client, pid, figure_id).json()["detail"]["code"] == "ai_off"

    client, pid, figure_id = _editable("fe-locked@example.com")
    assert client.put(f"/api/projects/{pid}/ai-locks/figure/{figure_id}").status_code == 200
    assert _ask(client, pid, figure_id).json()["detail"]["code"] == "ai_locked"

    client, pid, figure_id = _editable("fe-withdrawn@example.com")
    with SessionLocal() as db:
        db.get(UploadedDocument, db.get(Figure, uuid.UUID(figure_id)).uploaded_document_id).withdrawn_at = utcnow()
        db.commit()
    assert _edited(client, pid, figure_id).status == TaskStatus.failed
    assert [event["code"] for event in _audit(pid, "ai.failed")] == ["document_withdrawn"]
    assert fake_llm.requests == []


def test_a_figure_too_large_to_show_whole_is_refused_rather_than_cut(fake_llm):
    big = copy.deepcopy(SPEC)
    quote = {"quote": "Trust predicts collaboration", "section": "s" * 200}
    big["nodes"] += [
        {"id": f"n{i}", "label": f"Node {i}", "role": "control", "evidence": [dict(quote)] * 5} for i in range(30)
    ]
    client, pid, figure_id = _editable("fe-large@example.com", spec=big)

    assert _edited(client, pid, figure_id).status == TaskStatus.failed
    assert [event["code"] for event in _audit(pid, "ai.failed")] == ["figure_too_large"]
    assert fake_llm.requests == []
