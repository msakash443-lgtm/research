"""A task's result is saved only by the attempt that still owns it, for the workflow it was claimed under, and
together with the task's completion (X.295).

Each kind of task below is interrupted while its external call (or, for the similarity check, its computation) is
in progress.
"""

import json
import types
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import func, select, text, update

import app.task_handlers as handlers
from app import artifacts, similarity, task_runner
from app.database import SessionLocal, engine
from app.models import (
    AiSuggestion, AuditEvent, ClusterRun, Extraction, FigureCheck, ManuscriptOutput, Project, ProjectStage, ResearchRun,
    ScreeningDecision, SeedCheckRun, SimilarityCheck, Source, Task, TaskStatus, utcnow,
)
from app.task_queue import claim_next_task, reap_expired_tasks
from app.task_registry import FAILURE_HOOKS, HANDLERS, PermanentTaskError, register
from app.task_runner import run_one_task
from tests import test_ai_extraction, test_arc_retrieval, test_figure_accuracy_task, test_figure_correct_task, test_figure_edit
from tests import test_front_matter_integration, test_section_draft_api
from tests import test_requester_access as access
from tests.api_helpers import create_source, insert_project, start_research_run
from tests.test_requester_access import _scratch_object_store_and_flag, fake_embeddings  # noqa: F401  (fixtures)

pytestmark = pytest.mark.real_db  # row locks are only visible from another connection

ANSWER = {"answer": "Output rose [S1].", "confidence": 0.8, "insufficient_evidence": {"insufficient": False, "reason": ""}}


class World:
    """One queued task. `interrupt` runs during its first external call; its errors surface in `run`."""

    def __init__(self, fake_llm, monkeypatch, embeddings):
        self.fake_llm, self.monkeypatch, self.embeddings = fake_llm, monkeypatch, embeddings
        self.interrupt = lambda task: None
        self.error = None
        self.calls = 0

    def external_call(self):
        self.calls += 1
        if self.calls > 1:
            return
        with SessionLocal() as db:
            task = db.scalars(select(Task).where(Task.status == TaskStatus.running)).one()
        try:
            self.interrupt(task)
        except Exception as exc:  # handlers turn an error during a call into a failed step
            self.error = exc

    def answers(self, payload):
        def respond(_request):
            self.external_call()
            return access._message(payload)

        self.fake_llm.handler = respond

    def run(self, kind):
        self.pid, self.task_id, self.model, self.before = KINDS[kind](self)
        if self.task_id is not None:
            run_one_task(task_id=self.task_id)
        else:  # the extraction helper queues and runs in one step
            self.pid, self.task_id = test_ai_extraction._fallback_run(self.fake_llm, self.monkeypatch, self._extract)
        assert self.calls >= 1
        if self.error is not None:
            raise self.error

    def _extract(self, _model, _request):
        self.external_call()
        quote = "We study burnout among nurses."
        return test_ai_extraction._reply(quote, {"quote": quote, "page": 1, "section": "Abstract"})

    def saved(self):
        return access._count(self.model, self.pid) - self.before

    def task(self):
        with SessionLocal() as db:
            return db.get(Task, self.task_id)


def _section_draft(world):
    client, pid = access._signed_in_project()
    doc = test_section_draft_api._document(client, pid)
    test_section_draft_api._claim(client, pid, doc)
    world.answers({"draft": "Trust predicts collaboration."})
    return pid, access._queue(pid, handlers.SECTION_DRAFT, {"document_id": doc}), AiSuggestion, 0


def _workspace_action(world):
    client, pid = access._signed_in_project()
    doc = test_section_draft_api._document(client, pid)
    world.answers({"items": [{"text": "Which countries, and how many?"}]})
    payload = {"document_id": doc, "action": "challenge", "text": "Output rose in every country studied."}
    return pid, access._queue(pid, handlers.WORKSPACE_AI_ACTION, payload), AiSuggestion, 0


def _front_matter(world):
    _, pid, doc, version, _ = test_front_matter_integration._world()
    world.answers({"text": "An abstract of the saved section."})
    payload = {"document_id": doc, "source_version_id": version, "kind": "abstract"}
    return pid, access._queue(pid, handlers.FRONT_MATTER, payload), ManuscriptOutput, 0


def _similarity(world):
    _, pid, doc, version, _ = test_front_matter_integration._world()
    check = similarity.check

    def interrupted(*args):
        world.external_call()
        return check(*args)

    world.monkeypatch.setattr(similarity, "check", interrupted)
    payload = {"document_id": doc, "version_id": version, "provider": "internal"}
    return pid, access._queue(pid, handlers.SIMILARITY_CHECK, payload), SimilarityCheck, 0


def _figure(task_type, spec, reply, model):
    def build(world):
        client, pid = access._signed_in_project()
        figure_id = test_figure_correct_task._figure(pid, test_figure_correct_task._upload(client, pid), spec)
        world.answers(reply)
        payload = {"figure_id": figure_id, "number": 1, "instruction": "Rename Trust"}
        return pid, access._queue(pid, task_type, payload), model, 0

    return build


def _extraction(world):
    return None, None, Extraction, 0


def _prescreen(world):
    _, pid = access._screening_project(sources=2)
    world.answers(access.SCREENING_ANSWER)
    return pid, access._queue(pid, handlers.SCREENING_PRESCREEN, {}), ScreeningDecision, 0


def _seed_check(world):
    client, pid = access._screening_project(sources=1)
    assert client.post(f"/api/projects/{pid}/seeds", json={"title": "Seed", "doi": "10.1234/paper0"}).status_code == 201
    world.answers(access.SCREENING_ANSWER)
    return pid, access._queue(pid, handlers.SEED_FALSE_EXCLUSION_CHECK, {"run_id": str(uuid.uuid4())}), SeedCheckRun, 0


def _clustering(world):
    client, pid = access._signed_in_project()
    for n in range(3):
        create_source(client, pid, f"Paper {n}")
    world.embeddings.on_request = lambda _n: world.external_call()
    payload = {"run_id": str(uuid.uuid4()), "k": 2, "seed": 0}
    return pid, access._queue(pid, handlers.THEMATIC_CLUSTERING, payload), ClusterRun, 0


def _run_task(pid):
    with SessionLocal() as db:
        return db.scalar(select(Task.id).where(Task.project_id == uuid.UUID(pid), Task.type == handlers.RESEARCH_RUN))


def _research_run(world):
    from app.models import Claim

    client, pid = access._signed_in_project()
    access._verified_source(client, pid)
    start_research_run(client, pid)
    world.answers(ANSWER)
    return pid, _run_task(pid), Claim, 0


def _web_retrieval(world):
    client, pid = access._signed_in_project()
    access._verified_source(client, pid)
    test_arc_retrieval._mock_arc_http(world.monkeypatch, test_arc_retrieval._envelope(
        "completed", web_results=[{"title": "Found", "url": "https://example.org/found"}],
    ))
    arc = test_arc_retrieval.executor.ArcRetrievalClient
    retrieve = arc.retrieve

    def interrupted(self, topic):
        world.external_call()
        return retrieve(self, topic)

    world.monkeypatch.setattr(arc, "retrieve", interrupted)
    world.fake_llm.handler = lambda _request: access._message(ANSWER)
    response = client.post(
        f"/api/projects/{pid}/research-runs", json={"question": "Did output rise at all?", "use_web_retrieval": True}
    )
    assert response.status_code == 202, response.text
    return pid, _run_task(pid), Source, 1


KINDS = {
    "section_draft": _section_draft,
    "workspace_ai": _workspace_action,
    "front_matter": _front_matter,
    "similarity": _similarity,
    "figure_generate": _figure(
        handlers.FIGURE_GENERATE, test_figure_correct_task.SPEC, test_figure_correct_task.SPEC, AiSuggestion),
    "figure_correct": _figure(
        handlers.FIGURE_CORRECT, test_figure_correct_task.DANGLING, test_figure_correct_task.SPEC, AiSuggestion),
    "figure_edit": _figure(
        handlers.FIGURE_EDIT, test_figure_correct_task.SPEC, test_figure_edit.RENAMED, AiSuggestion),
    "figure_check": _figure(
        handlers.FIGURE_ACCURACY_CHECK, test_figure_accuracy_task.SPEC,
        test_figure_accuracy_task._labelled({"trust": "supported", "collab": "unsupported", "edge:0": "supported"}),
        FigureCheck),
    "extraction": _extraction,
    "prescreen": _prescreen,
    "seed_check": _seed_check,
    "clustering": _clustering,
    "research_run": _research_run,
    "web_retrieval": _web_retrieval,
}
GATED = {"prescreen", "seed_check"}


@pytest.fixture
def world(fake_llm, monkeypatch, fake_embeddings):  # noqa: F811
    return World(fake_llm, monkeypatch, fake_embeddings)


def _reenter(project_id):
    with SessionLocal() as db:
        project = db.get(Project, project_id, with_for_update=True)
        artifacts.reenter_stage(db, project, ProjectStage.idea, actor="tester", reason="Rework")
        db.commit()


@pytest.mark.parametrize("kind", KINDS)
def test_a_result_begun_before_a_re_entry_is_discarded_and_the_next_attempt_starts_over(world, kind):
    def interrupt(task):
        with engine.connect() as other:  # the external call holds neither row
            other.execute(text("SELECT 1 FROM tasks WHERE id = :id FOR UPDATE NOWAIT"), {"id": task.id})
            other.execute(text("SELECT 1 FROM projects WHERE id = :id FOR UPDATE NOWAIT"), {"id": task.project_id})
        _reenter(task.project_id)

    world.interrupt = interrupt
    world.run(kind)

    task = world.task()
    assert world.saved() == 0
    assert task.status == TaskStatus.queued and "earlier stage" in task.error, (task.status, task.error)

    run_one_task(now=utcnow() + timedelta(days=1), task_id=world.task_id)
    if kind in GATED:  # its gate went back to pending with the re-entry
        assert world.task().status == TaskStatus.blocked and world.saved() == 0
    else:
        assert world.task().status == TaskStatus.completed, world.task().error
        assert world.saved() > 0


@pytest.mark.parametrize("kind", KINDS)
def test_a_reclaimed_attempt_saves_nothing(world, kind):
    def interrupt(task):
        later = utcnow() + timedelta(days=1)
        assert reap_expired_tasks(later) == 1
        assert claim_next_task(later + timedelta(days=1), task.id).attempt == 2

    world.interrupt = interrupt
    world.run(kind)

    task = world.task()
    assert world.saved() == 0
    assert task.status == TaskStatus.running and task.attempts == 2 and task.finished_at is None


@pytest.mark.parametrize("kind", KINDS)
def test_a_worker_that_dies_after_saving_leaves_the_task_completed(world, kind, monkeypatch):
    def last_attempt(task):
        with SessionLocal() as db:
            db.execute(update(Task).where(Task.id == task.id).values(max_attempts=1))
            db.commit()

    monkeypatch.setattr(task_runner, "complete_task", lambda *a: False)  # the worker never gets to report
    world.interrupt = last_attempt
    world.run(kind)

    assert reap_expired_tasks(utcnow() + timedelta(days=1)) == 0
    task = world.task()
    assert task.status == TaskStatus.completed and task.error is None and task.finished_at is not None
    assert world.saved() > 0


def test_a_result_that_is_not_committed_does_not_complete_the_task():
    project_id = insert_project("Fences")

    def crash_before_commit(task):
        with SessionLocal() as db:
            db.get(Project, project_id).description = "result"
            task.finish(db)
            raise RuntimeError("connection lost")

    register("fence_crash")(crash_before_commit)
    try:
        with SessionLocal() as db:
            db.add(Task(project_id=project_id, type="fence_crash"))
            db.commit()
        run_one_task()
    finally:
        HANDLERS.pop("fence_crash")
    with SessionLocal() as db:
        task = db.scalars(select(Task)).one()
        assert task.status == TaskStatus.queued and "connection lost" in task.error
        assert db.get(Project, project_id).description is None


def test_a_failed_task_and_its_cleanup_become_visible_together():
    project_id = insert_project("Fences")
    seen = []

    def hook(task, db):
        db.get(Project, project_id).description = "cleaned up"
        db.flush()
        with SessionLocal() as other:
            seen.append((other.get(Task, task.id).status, other.get(Project, project_id).description))

    def fail(_task):
        raise PermanentTaskError("no")

    register("fence_hook", on_failure=hook)(fail)
    try:
        with SessionLocal() as db:
            db.add(Task(project_id=project_id, type="fence_hook"))
            db.add(Task(
                project_id=project_id, type="fence_hook", status=TaskStatus.running, attempts=3,
                lease_expires_at=utcnow() - timedelta(minutes=1),
            ))
            db.commit()
        run_one_task()
        assert reap_expired_tasks() == 1
    finally:
        HANDLERS.pop("fence_hook")
        FAILURE_HOOKS.pop("fence_hook")
    # A crash at any point inside the hook therefore leaves the task running, to be reaped again.
    assert seen == [(TaskStatus.running, None), (TaskStatus.running, "cleaned up")]
    with SessionLocal() as db:
        assert set(db.scalars(select(Task.status))) == {TaskStatus.failed}


def test_one_task_that_cannot_be_reaped_does_not_hold_up_the_others(monkeypatch):
    from app import task_queue

    project_id = insert_project("Fences")
    with SessionLocal() as db:
        tasks = [
            Task(project_id=project_id, type="x", status=TaskStatus.running, attempts=1, lease_expires_at=utcnow() - timedelta(minutes=1))
            for _ in range(3)
        ]
        db.add_all(tasks)
        db.commit()
        locked, broken, fine = (task.id for task in tasks)
    real = task_queue._fail_or_retry

    def fail_for_one(db, task, *args, **kwargs):
        if task.id == broken:
            raise RuntimeError("bad row")
        return real(db, task, *args, **kwargs)

    monkeypatch.setattr(task_queue, "_fail_or_retry", fail_for_one)
    with SessionLocal() as holder:
        holder.execute(select(Task.id).where(Task.id == locked).with_for_update())
        assert reap_expired_tasks() == 1
    with SessionLocal() as db:
        assert db.get(Task, fine).status == TaskStatus.queued
        assert {db.get(Task, i).status for i in (locked, broken)} == {TaskStatus.running}
        assert db.scalar(select(func.count()).select_from(AuditEvent).where(AuditEvent.action == "task.requeued")) == 1


def test_a_re_entry_ends_an_inline_research_run_instead_of_leaving_it_running(world, monkeypatch):
    from app.config import get_settings

    world.interrupt = lambda task: _reenter(task.project_id)
    client, pid = access._signed_in_project()
    access._verified_source(client, pid)
    world.answers(ANSWER)
    monkeypatch.setattr(get_settings(), "run_research_inline", True)
    run = start_research_run(client, pid)
    assert world.error is None and world.calls == 1
    assert run["status"] == "failed" and run["answer"] is None
    with SessionLocal() as db:
        assert db.scalars(select(Task.status)).one() == TaskStatus.failed
        assert db.scalars(select(ResearchRun)).one().completed_at is not None
