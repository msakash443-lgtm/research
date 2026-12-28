import json
import re
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import task_handlers, task_runner
from app.config import get_settings
from app.connectors.base import ConnectorBase, ConnectorError, PaperRecord, SearchPage
from app.database import SessionLocal
from app.main import app

from app.exit_conditions import ec_6_3
from app.models import Claim, ClaimEvidence, Project, ResearchRun, Source, SourceExcerpt, Task, TaskStatus, excerpt_hash, utcnow

TITLE = "Remote work and worker productivity: evidence from a field experiment"

AUTHORS = ["Ada Lovelace", "Grace Hopper"]
DOI = "10.1234/rw.2020"


def rec(title=TITLE, authors=tuple(AUTHORS), year=2020, doi=DOI, flags=()):
    return PaperRecord(connector="crossref", external_id="c1", title=title, authors=authors, year=year, doi=doi, quality_flags=flags)


class FakeService(ConnectorBase):
    def __init__(self, name, record=None, error=None, during=None):
        self.name, self.record, self.error, self.during = name, record, error, during

    def get_by_id(self, external_id):
        if self.during:
            self.during()
        if self.error:
            raise ConnectorError(self.error)
        return self.record

    def search(self, request):
        if self.error:
            raise ConnectorError(self.error)
        return SearchPage(records=(self.record,) if self.record else ())


@pytest.fixture
def services(monkeypatch):
    """Control what the verifier's services answer: services.record / services.error. `services.during` runs
    while a service is being asked."""
    state = type("S", (), {"record": rec(), "error": None, "during": None})()
    monkeypatch.setattr(get_settings(), "connectors_enabled", ["crossref"])
    monkeypatch.setattr(task_handlers, "build_connector", lambda name: FakeService(name, state.record, state.error, state.during))
    return state


@pytest.fixture
def world():
    tag = uuid.uuid4().hex[:8]
    c = TestClient(app)
    c.post("/api/auth/development/login", json={"email": f"sv-{tag}@example.com", "display_name": "V"})
    pid = c.post("/api/projects", json={"title": "Verify"}).json()["id"]
    return c, pid


def add(c, pid, **over):
    body = {"title": TITLE, "authors": AUTHORS, "year": 2020, "doi": DOI, **over}
    r = c.post(f"/api/projects/{pid}/sources", json=body)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def check(c, pid, sid):
    r = c.post(f"/api/projects/{pid}/sources/{sid}/check")
    assert r.status_code == 202, r.text
    while task_runner.run_one_task():
        pass


def get(c, pid, sid):
    return next(s for s in c.get(f"/api/projects/{pid}/sources").json() if s["id"] == sid)


def audit_of(c, pid, action):
    return [e for e in c.get(f"/api/projects/{pid}/audit").json() if e["action"] == action]


def test_a_matching_record_verifies_the_source_automatically_and_records_how(world, services):
    c, pid = world
    sid = add(c, pid)
    assert get(c, pid, sid)["metadata_verified"] is False

    check(c, pid, sid)

    s = get(c, pid, sid)
    assert s["metadata_verified"] is True and s["verification_method"] == "automatic" and s["verified_at"]
    assert s["verification"]["verdict"] == "verified" and s["verification"]["matched"] == "crossref:c1"
    (event,) = audit_of(c, pid, "source.verified")
    assert event["actor"] == "agent:citation-verifier" and event["payload_json"]["method"] == "automatic"
    assert event["payload_json"]["requested_by"]  # the person who asked is on the record
    assert audit_of(c, pid, "source.verification_checked")[0]["payload_json"]["verdict"] == "verified"


def test_other_verdicts_store_the_check_but_never_verify(world, services):
    c, pid = world
    for record, error, verdict in (
        (rec(year=2018, authors=("Jane Roe",)), None, "mismatch"),
        (None, None, "not_found"),
        (None, "HTTP 503", "unavailable"),
    ):
        services.record, services.error = record, error
        sid = add(c, pid, doi=f"10.1234/x{verdict}")
        check(c, pid, sid)
        s = get(c, pid, sid)
        assert s["metadata_verified"] is False and s["verification_method"] is None
        assert s["verification"]["verdict"] == verdict and s["verified_at"] is None
    assert audit_of(c, pid, "source.verified") == []


def test_an_incomplete_source_is_recorded_as_incomplete(world, services):
    c, pid = world
    sid = c.post(f"/api/projects/{pid}/sources", json={"title": "Only a title here"}).json()["id"]
    check(c, pid, sid)
    s = get(c, pid, sid)
    assert s["verification"]["verdict"] == "incomplete" and s["metadata_verified"] is False


def _retrieved(pid, **kw):
    with SessionLocal() as db:
        src = Source(project_id=uuid.UUID(pid), title=TITLE, authors=AUTHORS, year=2020, doi=DOI, source_type="openalex", origin="retrieved", **kw)
        db.add(src)
        db.commit()
        return str(src.id)


def test_an_automatic_check_is_not_a_persons_review(world, services):
    c, pid = world
    sid = _retrieved(pid)
    check(c, pid, sid)
    s = get(c, pid, sid)
    assert s["metadata_verified"] is True and s["verification_method"] == "automatic" and s["is_automated"] is True
    with SessionLocal() as db:
        assert db.scalar(select(Source.is_automated).where(Source.id == uuid.UUID(sid))) is True  # SQL agrees
        assert db.get(Source, uuid.UUID(sid)).reviewed_by_person is False

    confirmed = c.post(f"/api/projects/{pid}/sources/{sid}/verify").json()
    assert confirmed["verification_method"] == "human" and confirmed["is_automated"] is False
    with SessionLocal() as db:
        excerpt = SourceExcerpt(source_id=uuid.UUID(sid), content="Verified quote", content_hash=excerpt_hash("Verified quote"))
        db.add(excerpt)
        db.commit()
    confirmed = c.post(f"/api/projects/{pid}/sources/{sid}/verify").json()
    with SessionLocal() as db:
        excerpt = db.scalar(select(SourceExcerpt).where(SourceExcerpt.source_id == uuid.UUID(sid)))
        assert excerpt.verified_by and excerpt.verified_at
    human = [e for e in audit_of(c, pid, "source.verified") if e["payload_json"]["method"] == "human"]
    assert len(human) == 2 and human[0]["payload_json"]["confirmed_automatic_check"] is True


def test_the_prompt_says_an_automatic_check_is_not_a_review(world, services, fake_llm):
    c, pid = world
    sid = _retrieved(pid)
    with SessionLocal() as db:
        from app.models import SourceExcerpt, excerpt_hash

        db.add(SourceExcerpt(source_id=uuid.UUID(sid), content="An excerpt", content_hash=excerpt_hash("An excerpt")))
        db.commit()
    check(c, pid, sid)
    assert c.post(f"/api/projects/{pid}/sources/{sid}/verify").status_code == 200
    r = c.post(f"/api/projects/{pid}/research-runs", json={"question": "What does the evidence say?"})
    assert r.status_code == 202
    user = json.loads(fake_llm.requests[0].content)["messages"][1]["content"]
    assert "added by a researcher | Verified — may be cited." in user


def test_a_later_mismatch_revokes_an_automatic_verification_but_not_a_persons(world, services):
    c, pid = world
    auto = add(c, pid)
    check(c, pid, auto)
    assert get(c, pid, auto)["metadata_verified"] is True
    services.record = rec(year=2001)
    check(c, pid, auto)
    s = get(c, pid, auto)
    assert s["metadata_verified"] is False and s["verification_method"] is None and s["verification"]["verdict"] == "mismatch"
    assert len(audit_of(c, pid, "source.verification_revoked")) == 1

    human = add(c, pid, doi="10.1234/human")
    c.post(f"/api/projects/{pid}/sources/{human}/verify")
    check(c, pid, human)  # services now disagree
    h = get(c, pid, human)
    assert h["metadata_verified"] is True and h["verification_method"] == "human" and h["verification"]["verdict"] == "mismatch"


def test_source_revocation_unverifies_linked_claim_and_audits_it(world, services):
    c, pid = world
    sid = add(c, pid)
    with SessionLocal() as db:
        excerpt = SourceExcerpt(source_id=uuid.UUID(sid), content="Observed effect.", content_hash=excerpt_hash("Observed effect."))
        db.add(excerpt)
        db.flush()
        claim = Claim(project_id=uuid.UUID(pid), text="Observed effect [S1]", verified=False, created_by="reviewer")
        claim.evidence = [ClaimEvidence(source_id=uuid.UUID(sid), excerpt_id=excerpt.id, quote="Observed effect.")]
        db.add(claim)
        db.commit()
        claim.verified = True  # the DB refuses a claim inserted as verified; verify once evidence is stored
        db.commit()
        claim_id = claim.id
    check(c, pid, sid)
    services.record = rec(year=2001)
    check(c, pid, sid)
    with SessionLocal() as db:
        assert db.get(Claim, claim_id).verified is False
    events = audit_of(c, pid, "claim.verification_revoked")
    assert len(events) == 1 and str(claim_id) in events[0]["payload_json"]["claim_ids"]


@pytest.mark.real_db
def test_the_source_row_is_free_during_the_lookup_and_a_claim_verified_then_is_still_revoked(world, services):
    c, pid = world
    sid = add(c, pid)
    check(c, pid, sid)
    with SessionLocal() as db:
        excerpt = SourceExcerpt(source_id=uuid.UUID(sid), content="Observed effect.", content_hash=excerpt_hash("Observed effect."))
        db.add(excerpt)
        db.commit()
        evidence = [{"source_id": sid, "excerpt_id": str(excerpt.id), "quote": "Observed effect."}]
    claim = c.post(f"/api/projects/{pid}/claims", json={"text": "Observed effect", "strength": "moderate", "evidence": evidence})
    assert claim.status_code == 201, claim.text
    verified_meanwhile = []

    def verify_claim_meanwhile():
        with SessionLocal() as db:  # raises if the check holds the row
            db.scalar(select(Source.id).where(Source.id == uuid.UUID(sid)).with_for_update(nowait=True))
        verified_meanwhile.append(c.post(f"/api/projects/{pid}/claims/{claim.json()['id']}/verify").status_code)

    services.record, services.during = rec(year=2001), verify_claim_meanwhile
    check(c, pid, sid)
    assert verified_meanwhile == [200]  # the source was still verified at that moment
    assert get(c, pid, sid)["metadata_verified"] is False
    with SessionLocal() as db:
        assert db.get(Claim, uuid.UUID(claim.json()["id"])).verified is False


@pytest.mark.real_db
def test_a_person_verifying_during_the_lookup_is_not_overruled(world, services):
    c, pid = world
    sid = add(c, pid)
    check(c, pid, sid)
    services.record = rec(year=2001)
    services.during = lambda: c.post(f"/api/projects/{pid}/sources/{sid}/verify")
    check(c, pid, sid)
    s = get(c, pid, sid)
    assert (s["metadata_verified"], s["verification_method"], s["verification"]["verdict"]) == (True, "human", "mismatch")


@pytest.mark.real_db
def test_metadata_changed_during_the_lookup_is_looked_up_again(world, services):
    c, pid = world
    sid = add(c, pid)
    asked = []

    def correct_the_year_once():
        asked.append(1)
        if len(asked) == 1:
            with SessionLocal() as db:
                db.get(Source, uuid.UUID(sid)).year = 2001
                db.commit()

    services.during = correct_the_year_once
    check(c, pid, sid)
    s = get(c, pid, sid)
    assert len(asked) == 2 and s["year"] == 2001
    assert s["metadata_verified"] is False and s["verification"]["verdict"] == "mismatch"  # the service says 2020


@pytest.mark.real_db
def test_a_source_merged_away_during_the_lookup_is_left_alone(world, services):
    c, pid = world
    kept, sid = add(c, pid), add(c, pid)
    services.during = lambda: c.post(f"/api/projects/{pid}/sources/merge", json={"source_ids": [kept, sid], "keep": kept})
    check(c, pid, sid)
    with SessionLocal() as db:
        gone = db.get(Source, uuid.UUID(sid))
        assert gone.merged_into == uuid.UUID(kept) and gone.verification is None and gone.metadata_verified is False
        assert db.scalar(select(Task.status).where(Task.type == "source_check")) == TaskStatus.failed


def test_not_found_or_outage_does_not_revoke(world, services):
    c, pid = world
    sid = add(c, pid)
    check(c, pid, sid)
    services.record = None
    check(c, pid, sid)
    services.error = "HTTP 503"
    check(c, pid, sid)
    assert get(c, pid, sid)["metadata_verified"] is True and audit_of(c, pid, "source.verification_revoked") == []


def test_a_retraction_is_added_to_the_flags(world, services):
    c, pid = world
    services.record = rec(flags=("retracted",))
    sid = add(c, pid)
    check(c, pid, sid)
    assert "retracted" in get(c, pid, sid)["quality_flags"]

def test_a_retraction_discovered_during_source_check_unverifies_linked_claim(world, services):
    c, pid = world
    sid = add(c, pid)
    with SessionLocal() as db:
        run = ResearchRun(project_id=uuid.UUID(pid), question="Does X affect Y?", created_by="reviewer")
        db.add(run)
        db.flush()
        excerpt = SourceExcerpt(source_id=uuid.UUID(sid), content="Observed effect.", content_hash=excerpt_hash("Observed effect."))
        db.add(excerpt)
        db.flush()
        evidence = ClaimEvidence(
            source_id=uuid.UUID(sid), excerpt_id=excerpt.id, quote="Observed effect.",
            support_confirmed_by="reviewer", support_confirmed_at=utcnow(),
        )
        claim = Claim(
            project_id=uuid.UUID(pid), run_id=run.id, text="Observed effect [S1]",
            verified=False, created_by="reviewer", evidence=[evidence],
        )
        db.add(claim)
        db.commit()
        claim.verified = True
        db.commit()
        claim_id, evidence_id = claim.id, evidence.id

    services.record = rec(flags=("retracted",))
    check(c, pid, sid)

    with SessionLocal() as db:
        assert db.get(Claim, claim_id).verified is False
        evidence = db.get(ClaimEvidence, evidence_id)
        assert evidence.support_confirmed_by is None
        assert evidence.support_confirmed_at is None
        assert ec_6_3(db, db.get(Project, uuid.UUID(pid))).met is False
    claim_events = audit_of(c, pid, "claim.verification_revoked")
    assert len(claim_events) == 1
    assert claim_events[0]["payload_json"]["reason"] == "source_retracted"
    assert str(claim_id) in claim_events[0]["payload_json"]["claim_ids"]
    support_events = audit_of(c, pid, "citation.support_confirmation_revoked")
    assert len(support_events) == 1
    assert support_events[0]["payload_json"]["reason"] == "source_retracted"
    assert str(evidence_id) in support_events[0]["payload_json"]["evidence_ids"]



def test_merging_clears_a_stale_automatic_verification(world, services):
    c, pid = world
    a = add(c, pid)
    check(c, pid, a)
    b = add(c, pid)
    with SessionLocal() as db:
        db.get(Source, uuid.UUID(b)).abstract = "A brand new abstract from an unchecked duplicate."
        db.commit()
    merged = c.post(f"/api/projects/{pid}/sources/merge", json={"source_ids": [a, b], "keep": a}).json()
    assert merged["metadata_verified"] is False and merged["verification_method"] is None and merged["verification"] is None


def test_merging_any_claim_evidence_source_invalidates_verified_claim(world, services):
    c, pid = world
    kept = add(c, pid)
    merged = add(c, pid)
    with SessionLocal() as db:
        excerpt = SourceExcerpt(source_id=uuid.UUID(merged), content="Merged evidence.", content_hash=excerpt_hash("Merged evidence."))
        db.add(excerpt)
        db.flush()
        claim = Claim(project_id=uuid.UUID(pid), text="Merged evidence", verified=False, created_by="reviewer")
        claim.evidence = [ClaimEvidence(source_id=uuid.UUID(merged), excerpt_id=excerpt.id, quote="Merged evidence.")]
        db.add(claim)
        db.commit()
        claim.verified = True
        db.commit()
        claim_id = claim.id
    response = c.post(f"/api/projects/{pid}/sources/merge", json={"source_ids": [kept, merged], "keep": kept})
    assert response.status_code == 200, response.text
    with SessionLocal() as db:
        assert db.get(Claim, claim_id).verified is False
    events = audit_of(c, pid, "claim.verification_revoked")
    assert any(str(claim_id) in event["payload_json"]["claim_ids"] and event["payload_json"]["reason"] == "source_merge" for event in events)


def test_a_source_check_request_is_validated(world, services, monkeypatch):
    c, pid = world
    sid = add(c, pid)
    assert c.post(f"/api/projects/{pid}/sources/{uuid.uuid4()}/check").status_code == 404
    assert c.post(f"/api/projects/{pid}/sources/{sid}/check").status_code == 202
    assert c.post(f"/api/projects/{pid}/sources/{sid}/check").status_code == 409  # one pending check per source
    monkeypatch.setattr(get_settings(), "connectors_enabled", [])
    other = add(c, pid, doi="10.1234/other")
    assert c.post(f"/api/projects/{pid}/sources/{other}/check").status_code == 400


def test_only_the_person_route_and_the_verifier_can_set_metadata_verified():
    app_dir = Path(__file__).resolve().parents[1] / "app"
    pattern = re.compile(r"metadata_verified\s*=\s*True")
    setters = sorted(p.name for p in app_dir.rglob("*.py") if pattern.search(p.read_text(encoding="utf-8")))
    assert setters == ["source_verification.py", "sources.py"]
    handler = (app_dir / "task_handlers.py").read_text(encoding="utf-8")
    assert "verify_source(" in handler and pattern.search(handler) is None
