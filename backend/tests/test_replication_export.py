import csv
import hashlib
import io
import json
import uuid
import zipfile

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.database import Base, SessionLocal
from app.main import app
from app.models import (
    AiSuggestion, AuditEvent, Cluster, ClusterMember, ClusterRun, Note, Project, ScreeningDecision, SeedCheckRun, SourceEmbedding, Task,
)
from app.prescreen import run_prescreen
from app.replication_export import CHILD_TABLES, EXCLUDED_TABLES, NOT_EXPORTED, project_tables, schema_revision
from app.seed_check_runner import run_seed_check
from app.suggestion_store import act
from tests.api_helpers import create_source, sign_in
from tests.test_prescreen import ScriptedLLM, answer


@pytest.fixture
def world():
    tag = uuid.uuid4().hex[:8]
    owner = sign_in(f"rep-{tag}@example.com")
    pid = owner.post("/api/projects", json={"title": "Replication"}).json()["id"]
    sid = owner.post(f"/api/projects/{pid}/sources", json={
        "title": "=HYPERLINK(\"http://evil\")", "evidence_excerpt": "Sleep improves recall.", "locator": "p. 3"}).json()["id"]
    owner.put(f"/api/projects/{pid}/criteria", json={"framework": "custom", "criteria": [
        {"kind": "include", "text": "Empirical"}, {"kind": "exclude", "text": "Opinion"}]})
    owner.post(f"/api/projects/{pid}/screening/decisions", json={"source_id": sid, "decision": "include", "reason_code": "I1"})
    owner.post(f"/api/projects/{pid}/research-runs", json={"question": "What does sleep do to memory?"})
    other = owner.post("/api/projects", json={"title": "Other project"}).json()["id"]
    other_source = owner.post(f"/api/projects/{other}/sources", json={"title": "Belongs elsewhere"}).json()["id"]
    with SessionLocal() as db:
        user_id = db.scalar(select(AuditEvent.actor).where(AuditEvent.action == "project.created")) or "u"
        run = ClusterRun(project_id=uuid.UUID(pid), model_id="emb-1", k=2, seed=0, n_sources=1, created_by=user_id,
                         clusters=[Cluster(position=1, label="Cluster 1", members=[ClusterMember(source_id=uuid.UUID(sid), distance=0.1)])])
        db.add(run)
        db.add(SourceEmbedding(project_id=uuid.UUID(pid), source_id=uuid.UUID(sid), model="emb-1", text_hash="h" * 64, dims=2, vector=[0.25, 0.75]))
        db.add(ClusterRun(project_id=uuid.UUID(other), model_id="emb-1", k=2, seed=0, n_sources=1, created_by=user_id,
                          clusters=[Cluster(position=1, label="Other cluster", members=[ClusterMember(source_id=uuid.UUID(other_source), distance=0.2)])]))
        db.commit()
    return {"owner": owner, "pid": pid, "sid": sid, "other": other, "email": f"rep-{tag}@example.com"}


def download(world, client=None):
    response = (client or world["owner"]).get(f"/api/projects/{world['pid']}/export/replication")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/zip"
    assert response.headers["content-disposition"].startswith('attachment; filename="replication-')
    return zipfile.ZipFile(io.BytesIO(response.content))


def data(archive, table):
    return json.loads(archive.read(f"data/{table}.json"))


def test_the_manifest_checksums_every_file(world):
    archive = download(world)
    manifest = json.loads(archive.read("manifest.json"))
    names = set(archive.namelist()) - {"manifest.json"}
    assert set(manifest["files"]) == names
    for name, entry in manifest["files"].items():
        body = archive.read(name)
        assert hashlib.sha256(body).hexdigest() == entry["sha256"] and len(body) == entry["bytes"]
    assert manifest["project_id"] == world["pid"] and manifest["format_version"] == 1
    assert manifest["schema_revision"] == schema_revision() and manifest["schema_revision"]
    assert "README.md" in names and "derived/prisma.json" in names


def test_it_holds_the_project_record_and_nothing_from_other_projects(world):
    archive = download(world)
    assert [p["id"] for p in data(archive, "projects")] == [world["pid"]]
    for name in archive.namelist():
        if name.endswith(".json") and name.startswith("data/"):
            assert world["other"] not in archive.read(name).decode(), name
    assert [s["id"] for s in data(archive, "sources")] == [world["sid"]]
    assert data(archive, "source_excerpts")[0]["content"] == "Sleep improves recall."
    assert {c["code"] for c in data(archive, "screening_criteria")} == {"I1", "E1"}
    assert [d["decision"] for d in data(archive, "screening_decisions")] == ["include"]
    assert len(data(archive, "research_runs")) == 1 and "input_snapshot" in data(archive, "research_runs")[0]
    assert [c["label"] for c in data(archive, "clusters")] == ["Cluster 1"]
    assert len(data(archive, "cluster_members")) == 1
    assert {e["action"] for e in data(archive, "audit_events")} >= {"project.created", "source.created"}
    manifest = json.loads(archive.read("manifest.json"))
    assert manifest["row_counts"]["sources"] == 1 and manifest["row_counts"]["cluster_members"] == 1


def test_private_and_derived_data_is_left_out_and_said_so(world):
    with SessionLocal() as db:
        assert db.scalar(select(Task.id).where(Task.project_id == uuid.UUID(world["pid"])))  # the run queued a task
    archive = download(world)
    names = archive.namelist()
    assert not any(n.startswith(("data/notes.", "data/tasks.", "data/users.", "data/external_identities.")) for n in names)
    embedding = data(archive, "source_embeddings")[0]
    assert "vector" not in embedding and embedding["text_hash"] == "h" * 64
    assert all(world["email"] not in archive.read(n).decode() for n in names)
    manifest = json.loads(archive.read("manifest.json"))
    assert set(manifest["excluded"]["tables"]) == {
        "notes", "tasks", "users", "external_identities", "note_revisions", "note_attachments", "connector_breaker_state",
        "assistant_conversations", "assistant_messages", "embedding_spaces", "n8n_notification_tokens", "stored_file_deletions",
        "project_invites",
    }
    assert not any("n8n_notification_tokens" in n for n in names)
    assert "vector" in manifest["excluded"]["columns"]["source_embeddings"]


def test_csv_cells_cannot_start_a_formula(world):
    archive = download(world)
    rows = list(csv.DictReader(io.StringIO(archive.read("data/sources.csv").decode())))
    assert rows[0]["title"].startswith("'=HYPERLINK")
    assert json.loads(archive.read("data/sources.json"))[0]["title"].startswith("=HYPERLINK")  # JSON keeps the real value


def test_the_export_is_audited_and_repeatable(world):
    first = download(world)
    second = download(world)
    data_files = [n for n in first.namelist() if n.startswith("data/") and "audit_events" not in n]
    assert data_files and all(first.read(n) == second.read(n) for n in data_files)
    with SessionLocal() as db:
        events = db.scalars(select(AuditEvent).where(AuditEvent.action == "project.replication_exported")).all()
    assert len(events) == 2 and events[0].payload_json["row_counts"]["sources"] == 1
    assert "project.replication_exported" in {e["action"] for e in data(second, "audit_events")}  # the first export is in the second


def test_the_package_leaves_out_invited_peoples_emails_and_who_took_a_review_snapshot_by_email(world):
    owner, pid = world["owner"], world["pid"]
    invited = f"invited-{uuid.uuid4().hex[:8]}@example.com"
    assert owner.post(f"/api/projects/{pid}/members", json={"email": invited, "role": "reviewer"}).status_code == 202
    assert owner.post(f"/api/projects/{pid}/manuscript-review/snapshots").status_code == 201

    archive = download(world)

    for name in archive.namelist():
        body = archive.read(name).decode()
        assert invited not in body and world["email"] not in body, name
    assert len(data(archive, "manuscript_review_snapshots")) == 1
    assert "project_invites" in json.loads(archive.read("manifest.json"))["excluded"]["tables"]


def test_a_stranger_may_not_export_the_replication_package(world):
    stranger = sign_in(f"stranger-{uuid.uuid4().hex[:8]}@example.com")
    assert stranger.get(f"/api/projects/{world['pid']}/export/replication").status_code in (403, 404)


def test_every_table_is_either_exported_or_excluded_with_a_reason():
    """Adding a table forces a decision: export it (project_id or CHILD_TABLES) or list why not."""
    exported = {t.name for t in project_tables()} | {name for name, _, _ in CHILD_TABLES} | {"projects"}
    excluded = set(EXCLUDED_TABLES) | set(NOT_EXPORTED)
    assert exported.isdisjoint(excluded)
    assert set(Base.metadata.tables) == exported | excluded
    assert Note.__tablename__ in excluded  # notes are per-user


def test_the_package_carries_known_items_recall_report_and_bibtex_of_verified_sources_only(world):
    """X.8.4: the reproducibility files the spec asks for, identical to what the live endpoints return;
    only metadata-verified sources reach the .bib (plan rule 24)."""
    owner, pid = world["owner"], world["pid"]
    seed = owner.post(f"/api/projects/{pid}/seeds", json={"title": "A Known Gold Paper", "year": 2020})
    assert seed.status_code in (200, 201), seed.text
    verified = owner.post(f"/api/projects/{pid}/sources", json={
        "title": "Verified Paper", "authors": ["Smith, Jo"], "year": 2021, "doi": "10.1000/verified"}).json()["id"]
    with SessionLocal() as db:
        from app.models import Source

        db.get(Source, uuid.UUID(verified)).metadata_verified = True
        db.commit()
    archive = download(world)
    names = set(archive.namelist())
    assert {"derived/known_items.json", "derived/recall_report.json", "derived/references.bib"} <= names
    assert json.loads(archive.read("derived/known_items.json")) == owner.get(f"/api/projects/{pid}/known-items").json()
    recall = json.loads(archive.read("derived/recall_report.json"))
    assert recall == owner.get(f"/api/projects/{pid}/recall-report").json()
    assert (recall["gold_papers"], recall["status"], recall["meets_target"]) == (1, "not_searched", None)  # no search ran: not a pass
    bib = archive.read("derived/references.bib").decode()
    assert "Verified Paper" in bib and "10.1000/verified" in bib
    assert "HYPERLINK" not in bib  # the unverified source from the fixture is left out
    manifest = json.loads(archive.read("manifest.json"))
    assert {"derived/known_items.json", "derived/recall_report.json", "derived/references.bib"} <= set(manifest["files"])


def test_an_empty_gold_set_still_gives_a_package_with_all_three_files(world):
    archive = download(world)
    assert archive.read("derived/references.bib") == b""  # fixture source is unverified
    assert json.loads(archive.read("derived/recall_report.json"))["status"] == "no_gold_set"
    assert "derived/known_items.json" in archive.namelist()


AI_RATIONALE = "Reads like an opinion piece."
AI_TABLES = ("screening_decisions", "ai_suggestions", "ai_suggestion_events", "auto_exclude_audits", "seed_check_runs", "audit_events")


def _ai_excludes_a_paper(world):
    """The AI pre-screens one new paper, samples it as an auto-exclude and answers a seed check about it. Then a
    co-reviewer decides it and accepts the AI's suggestion. The owner has not decided it."""
    owner, pid = world["owner"], world["pid"]
    sid = create_source(owner, pid, "Paper 1", doi="10.1000/blind")
    assert owner.post(f"/api/projects/{pid}/seeds", json={"title": "Paper 1", "doi": "10.1000/blind"}).status_code in (200, 201)
    reply = answer("exclude", "E1", 0.95, AI_RATIONALE)
    with SessionLocal() as db:
        project = db.get(Project, uuid.UUID(pid))
        project.ai_autoexclude_enabled = True
        db.commit()
        result = run_prescreen(db, project, llm=ScriptedLLM([reply]), min_confidence=0.6, actor="worker", autoexclude_sample_rate=1.0)
        assert result.suggested == 1
        run_seed_check(db, project, llm=ScriptedLLM([reply]), min_confidence=0.6, autoexclude_default_threshold=0.9,
                       actor="worker", run_id=uuid.uuid4())
        db.add(ScreeningDecision(project_id=project.id, source_id=uuid.UUID(sid), stage="title_abstract", seq=2, decision="include",
                                 reason_code="I1", decided_by="human", decider="co-reviewer"))
        db.commit()
        act(db, db.scalars(select(AiSuggestion).where(AiSuggestion.target_id == sid)).one(), "accepted", "co-reviewer")
        db.add(AuditEvent(project_id=project.id, actor="worker", action="screening.ai_failed",
                          payload_json={"source_id": sid, "reason": "it suggested 'exclude' without an evidence quote"}))
        db.commit()
    return sid


def _ai_traces(archive, sid):
    """Which tables of the package say something about the AI's judgment on the source."""
    suggestions = {s["id"] for s in data(archive, "ai_suggestions") if s["target_id"] == sid}
    found = {
        "screening_decisions": [d for d in data(archive, "screening_decisions") if d["source_id"] == sid and d["decided_by"] == "ai"],
        "ai_suggestions": suggestions,
        "ai_suggestion_events": data(archive, "ai_suggestion_events"),
        "auto_exclude_audits": data(archive, "auto_exclude_audits"),
        "seed_check_runs": data(archive, "seed_check_runs"),
        "audit_events": {e["action"] for e in data(archive, "audit_events")} & {
            "screening.ai_suggested", "screening.ai_failed", "screening.autoexclude_sampled", "screening.seed_check_run",
            "suggestion.created", "suggestion.accepted"},
    }
    assert set(found) == set(AI_TABLES)
    return {table for table, rows in found.items() if rows}


@pytest.mark.parametrize("dual_screen", [False, True])
def test_ai_screening_judgments_are_withheld_until_the_exporter_decides_the_record(world, dual_screen):
    sid = _ai_excludes_a_paper(world)
    with SessionLocal() as db:
        db.get(Project, uuid.UUID(world["pid"])).dual_screen_enabled = dual_screen
        db.commit()
    archive = download(world)
    assert _ai_traces(archive, sid) == set()
    everything = "".join(archive.read(name).decode() for name in archive.namelist())
    assert AI_RATIONALE not in everything and "without an evidence quote" not in everything
    # The co-reviewer's own decisions stay (owner decision 2026-10-19), without the event that ties one to the AI.
    assert [d["decision"] for d in data(archive, "screening_decisions") if d["decider"] == "co-reviewer"] == ["include", "exclude"]
    assert "from_suggestion_id" not in everything
    manifest = json.loads(archive.read("manifest.json"))
    assert manifest["screening_blinding"]["ai_suggestions_withheld"] == 1
    assert manifest["row_counts"]["ai_suggestions"] == 0 and manifest["row_counts"]["auto_exclude_audits"] == 0

    decisions = f"/api/projects/{world['pid']}/screening/decisions"
    assert world["owner"].post(decisions, json={"source_id": sid, "decision": "include", "reason_code": "I1"}).status_code == 201
    revealed = download(world)
    assert _ai_traces(revealed, sid) == set(AI_TABLES)
    assert json.loads(revealed.read("manifest.json"))["screening_blinding"]["ai_suggestions_withheld"] == 0

    assert world["owner"].post(f"{decisions}/undo", json={"source_id": sid}).status_code == 201
    assert _ai_traces(download(world), sid) == set()  # taking the decision back blinds the record again


@pytest.mark.parametrize("dual_screen", [False, True])
def test_the_live_audit_trail_follows_the_same_rule_as_the_package(world, dual_screen):
    sid = _ai_excludes_a_paper(world)
    owner, base = world["owner"], f"/api/projects/{world['pid']}"
    with SessionLocal() as db:
        project = db.get(Project, uuid.UUID(world["pid"]))
        project.dual_screen_enabled = dual_screen
        db.add(AuditEvent(project_id=project.id, actor="co-reviewer", action="screening.autoexclude_reviewed",
                          payload_json={"audit_id": str(uuid.uuid4()), "source_id": sid, "outcome": "confirm"}))
        db.add(AuditEvent(project_id=project.id, actor="worker", action="test.no_payload"))
        db.commit()
    judgments = {
        "screening.ai_suggested", "screening.ai_failed", "screening.autoexclude_sampled", "screening.autoexclude_reviewed",
        "screening.seed_check_run", "suggestion.created", "suggestion.accepted",
    }

    def trails():
        listed = owner.get(f"{base}/audit", params={"limit": 1000}).json()
        exported = owner.get(f"{base}/audit/export").json()
        packaged = data(download(world), "audit_events")  # last: the download adds an event of its own afterwards
        assert {e["id"] for e in listed} == {e["id"] for e in exported} == {e["id"] for e in packaged}
        return listed

    hidden = trails()
    assert judgments.isdisjoint(e["action"] for e in hidden)
    assert not any("from_suggestion_id" in (e["payload_json"] or {}) for e in hidden)
    assert "test.no_payload" in {e["action"] for e in hidden}  # an event without a payload is not lost

    decisions = f"{base}/screening/decisions"
    assert owner.post(decisions, json={"source_id": sid, "decision": "include", "reason_code": "I1"}).status_code == 201
    shown = trails()
    assert judgments <= {e["action"] for e in shown}
    assert any("from_suggestion_id" in (e["payload_json"] or {}) for e in shown)

    assert owner.post(f"{decisions}/undo", json={"source_id": sid}).status_code == 201
    assert judgments.isdisjoint(e["action"] for e in trails())


def test_one_undecided_record_does_not_withhold_the_ai_judgments_on_decided_ones(world):
    undecided = _ai_excludes_a_paper(world)
    decided = create_source(world["owner"], world["pid"], "Paper 2")
    with SessionLocal() as db:
        project = db.get(Project, uuid.UUID(world["pid"]))
        run_prescreen(db, project, llm=ScriptedLLM([answer("include", "I1", 0.9)]), min_confidence=0.6, actor="worker")
        assert db.scalar(select(SeedCheckRun.id).where(SeedCheckRun.project_id == project.id))
    world["owner"].post(f"/api/projects/{world['pid']}/screening/decisions", json={"source_id": decided, "decision": "maybe"})
    archive = download(world)
    assert [d["source_id"] for d in data(archive, "screening_decisions") if d["decided_by"] == "ai"] == [decided]
    assert [s["target_id"] for s in data(archive, "ai_suggestions")] == [decided]
    suggested = [e["payload_json"]["source_id"] for e in data(archive, "audit_events") if e["action"] == "screening.ai_suggested"]
    assert suggested == [decided] and undecided not in suggested


def test_the_export_carries_kappa_and_the_conflicts_it_was_computed_from(world):
    """Two reviewers on four sources: they agree on three (include, include, exclude), disagree on one.
    Hand-computed: p_o = 3/4; p_a(include) = 3/4, p_b(include) = 2/4, so p_e = 3/4*2/4 + 1/4*2/4 = 1/2 and
    kappa = (3/4 - 1/2) / (1 - 1/2) = 0.5."""
    owner, pid = world["owner"], world["pid"]
    sids = [owner.post(f"/api/projects/{pid}/sources", json={"title": f"Paper {letter}"}).json()["id"] for letter in "ABCD"]
    votes = {"alice": ["include", "include", "exclude", "include"], "bob": ["include", "include", "exclude", "exclude"]}
    with SessionLocal() as db:
        for seq, decider in enumerate(votes, start=1):  # alice is seq 1 and bob seq 2 on every source
            for sid, decision in zip(sids, votes[decider]):
                db.add(ScreeningDecision(project_id=uuid.UUID(pid), source_id=uuid.UUID(sid), stage="title_abstract", seq=seq,
                                         decision=decision, decided_by="human", decider=decider))
        db.commit()
    title_abstract = json.loads(download(world).read("derived/agreement.json"))["title_abstract"]
    assert (title_abstract["n"], title_abstract["agreed"]) == (4, 3)
    assert title_abstract["kappa"] == pytest.approx(0.5)
    assert title_abstract["scope"]["two_reviewers"] == 4
    assert [c["title"] for c in title_abstract["conflicts"]] == ["Paper D"]
    assert [d["decider"] for d in title_abstract["conflicts"][0]["decisions"]] == ["alice", "bob"]
