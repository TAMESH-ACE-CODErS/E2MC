"""T2-C: AutomationRun lifecycle, snapshots, and creation validation."""

import threading

import pytest
from sqlalchemy.exc import IntegrityError

from api.app.db import Base, build_engine, build_session_factory
from api.app.models import AutomationProfile, AutomationRun, Project, SourceAnalysis
from api.app.services.automation_service import (
    AutomationRunError,
    InvalidRunTransitionError,
    RunNotFoundError,
    create_run,
    request_cancel,
    transition_run,
)


@pytest.fixture
def factory(settings):
    engine = build_engine(settings)
    Base.metadata.create_all(engine)
    return build_session_factory(engine)


@pytest.fixture
def project_row(factory):
    with factory() as session:
        project = Project(name="Run project", document_json="{}")
        session.add(project)
        session.commit()
        return project.id


def _profile(factory, project_id, **overrides):
    with factory() as session:
        profile = AutomationProfile(
            project_id=project_id,
            name=overrides.get("name", "Profile"),
            outputs_json='["shorts"]',
            output_counts_json='{"shorts": 3}',
            theme=overrides.get("theme", "Original theme"),
            edit_profile_ids_json='["original"]',
        )
        session.add(profile)
        session.commit()
        return profile.id


def _source(factory, project_id):
    with factory() as session:
        source = SourceAnalysis(
            project_id=project_id,
            filename="clip.mp4",
            sha256="ef" * 32,
            origin_type="local_upload",
        )
        session.add(source)
        session.commit()
        return source.id


def _walk(factory, run_id, *statuses, **kwargs):
    run = None
    with factory() as session:
        for status in statuses:
            run = transition_run(session, run_id, status, **kwargs)
    return run


# ---------------------------------------------------------------------------
# creation + snapshot stability
# ---------------------------------------------------------------------------


def test_create_run_defaults_to_queued(factory, project_row):
    with factory() as session:
        run = create_run(session, project_id=project_row)
    assert run.status == "QUEUED"
    assert run.phase == "queued"
    assert run.profile_id is None and run.source_analysis_id is None
    assert run.retry_count == 0
    assert run.cancel_requested is False
    assert run.started_at is None and run.finished_at is None


def test_create_run_unknown_project_rejected(factory):
    with factory() as session, pytest.raises(RunNotFoundError):
        create_run(session, project_id="nope")


def test_create_run_snapshots_profile_and_is_stable(factory, project_row):
    import json

    profile_id = _profile(factory, project_row)
    source_id = _source(factory, project_row)
    with factory() as session:
        run = create_run(
            session,
            project_id=project_row,
            profile_id=profile_id,
            source_analysis_id=source_id,
        )
        snapshot = json.loads(run.config_snapshot_json)
        assert snapshot["profile_id"] == profile_id
        assert snapshot["theme"] == "Original theme"
        assert snapshot["output_counts"] == {"shorts": 3}

    # Editing the profile afterwards must not rewrite the stored run.
    with factory() as session:
        profile = session.get(AutomationProfile, profile_id)
        profile.theme = "Edited theme"
        profile.output_counts_json = '{"shorts": 99}'
        session.commit()

    with factory() as session:
        stored = session.get(AutomationRun, run.id)
        snapshot = json.loads(stored.config_snapshot_json)
        assert snapshot["theme"] == "Original theme"
        assert snapshot["output_counts"] == {"shorts": 3}


def test_create_run_cross_project_references_rejected(factory, project_row):
    with factory() as session:
        other_project = Project(name="Other", document_json="{}")
        session.add(other_project)
        session.commit()
        other_project_id = other_project.id
    other_profile = _profile(factory, other_project_id, name="Other project profile")
    other_source = _source(factory, other_project_id)

    with factory() as session:
        with pytest.raises(AutomationRunError):
            create_run(session, project_id=project_row, profile_id="missing")
        with pytest.raises(AutomationRunError):
            # Profile belongs to a different project than the run's project.
            create_run(session, project_id=project_row, profile_id=other_profile)
        with pytest.raises(AutomationRunError):
            create_run(session, project_id=project_row, source_analysis_id=other_source)


def test_create_run_explicit_snapshot_bounded(factory, project_row):
    with factory() as session:
        with pytest.raises(AutomationRunError):
            create_run(session, project_id=project_row, config_snapshot={"blob": "x" * 20000})


def test_run_foreign_keys_enforced(factory):
    with factory() as session:
        session.add(AutomationRun(project_id="does-not-exist", status="QUEUED"))
        with pytest.raises(IntegrityError):
            session.commit()


# ---------------------------------------------------------------------------
# lifecycle transitions
# ---------------------------------------------------------------------------


def test_happy_path_walk_to_completed(factory, project_row):
    with factory() as session:
        run = create_run(session, project_id=project_row)
        run_id = run.id
    run = _walk(
        factory,
        run_id,
        "RESOLVING",
        "INGESTING",
        "ANALYZING",
        "SELECTING",
        "RENDERING",
        "QUALITY_CHECK",
        "REVIEW",
        "COMPLETED",
    )
    assert run.status == "COMPLETED"
    assert run.phase == "completed"
    assert run.started_at is not None
    assert run.finished_at is not None and run.finished_at >= run.started_at


def test_phase_mirrors_status(factory, project_row):
    with factory() as session:
        run = create_run(session, project_id=project_row)
        run = transition_run(session, run.id, "INGESTING")
        assert run.phase == "ingesting"


def test_illegal_transitions_rejected(factory, project_row):
    with factory() as session:
        run = create_run(session, project_id=project_row)
        with pytest.raises(InvalidRunTransitionError):
            transition_run(session, run.id, "COMPLETED")  # cannot skip the pipeline
        with pytest.raises(InvalidRunTransitionError):
            transition_run(session, run.id, "ANALYZING")
        with pytest.raises(InvalidRunTransitionError):
            transition_run(session, run.id, "BOGUS")
        # Row untouched by the rejected attempts.
        session.refresh(run)
        assert run.status == "QUEUED"


def test_upload_path_may_skip_resolving(factory, project_row):
    with factory() as session:
        run = create_run(session, project_id=project_row)
        run = transition_run(session, run.id, "INGESTING")
        assert run.status == "INGESTING"


def test_failure_keeps_phase_then_retry_reopens(factory, project_row):
    with factory() as session:
        run = create_run(session, project_id=project_row)
        run_id = run.id
    _walk(factory, run_id, "INGESTING", "ANALYZING")
    run = _walk(
        factory, run_id, "FAILED", error_code="probe_failed", error_summary="Probe blew up."
    )
    assert run.status == "FAILED"
    assert run.phase == "analyzing"  # where it stopped
    assert run.error_code == "probe_failed"
    assert run.error_summary == "Probe blew up."
    assert run.finished_at is not None

    run = _walk(factory, run_id, "QUEUED")
    assert run.status == "QUEUED" and run.phase == "queued"
    assert run.retry_count == 1
    assert run.error_code is None and run.error_summary is None
    assert run.finished_at is None
    assert run.started_at is not None  # original start retained


def test_terminal_states_enforced(factory, project_row):
    with factory() as session:
        done = create_run(session, project_id=project_row)
        _walk(factory, done.id, "INGESTING", "ANALYZING", "SELECTING", "RENDERING",
              "QUALITY_CHECK", "REVIEW", "COMPLETED")
        with pytest.raises(InvalidRunTransitionError):
            transition_run(session, done.id, "FAILED")
        with pytest.raises(InvalidRunTransitionError):
            transition_run(session, done.id, "QUEUED")

        cancelled = create_run(session, project_id=project_row)
        transition_run(session, cancelled.id, "CANCELLED")
        with pytest.raises(InvalidRunTransitionError):
            transition_run(session, cancelled.id, "QUEUED")
        with pytest.raises(InvalidRunTransitionError):
            transition_run(session, cancelled.id, "INGESTING")


def test_error_fields_only_valid_on_failure(factory, project_row):
    with factory() as session:
        run = create_run(session, project_id=project_row)
        with pytest.raises(AutomationRunError):
            transition_run(session, run.id, "INGESTING", error_code="wrong_place")
        with pytest.raises(AutomationRunError):
            transition_run(session, run.id, "FAILED", error_summary="x" * 2001)
        with pytest.raises(AutomationRunError):
            transition_run(session, run.id, "FAILED", error_code="Not A Code!")
        session.refresh(run)
        assert run.status == "QUEUED"


def test_transition_unknown_run(factory):
    with factory() as session, pytest.raises(RunNotFoundError):
        transition_run(session, "missing", "INGESTING")


def test_request_cancel(factory, project_row):
    with factory() as session:
        run = create_run(session, project_id=project_row)
        run = request_cancel(session, run.id)
        assert run.cancel_requested is True
        run = request_cancel(session, run.id)  # idempotent while active
        assert run.cancel_requested is True

        done = create_run(session, project_id=project_row)
        _walk(factory, done.id, "INGESTING", "ANALYZING", "SELECTING", "RENDERING",
              "QUALITY_CHECK", "REVIEW", "COMPLETED")
        with pytest.raises(InvalidRunTransitionError):
            request_cancel(session, done.id)


# ---------------------------------------------------------------------------
# concurrency: CAS guarantees exactly one winner
# ---------------------------------------------------------------------------


def test_stale_session_transition_loses_cas(factory, project_row):
    with factory() as session:
        run = create_run(session, project_id=project_row)
        run_id = run.id

    session_a = factory()
    session_b = factory()
    try:
        stale = session_a.get(AutomationRun, run_id)
        assert stale.status == "QUEUED"  # A observed QUEUED

        transition_run(session_b, run_id, "RESOLVING")  # B wins the race

        # A's identity-map copy still reads QUEUED, so its transition
        # passes the legality check but must lose the CAS update.
        with pytest.raises(InvalidRunTransitionError):
            transition_run(session_a, run_id, "CANCELLED")
    finally:
        session_a.close()
        session_b.close()

    with factory() as session:
        assert session.get(AutomationRun, run_id).status == "RESOLVING"


def test_concurrent_transitions_exactly_one_wins(factory, project_row):
    for _attempt in range(3):
        with factory() as session:
            run = create_run(session, project_id=project_row)
            run_id = run.id

        barrier = threading.Barrier(2)
        outcomes: list[str] = []

        def attempt(target):
            session = factory()
            try:
                barrier.wait(timeout=10)
                transition_run(session, run_id, target)
                outcomes.append("ok")
            except InvalidRunTransitionError:
                outcomes.append("rejected")
            except Exception as exc:  # pragma: no cover - diagnostic path
                outcomes.append(f"error:{type(exc).__name__}")
            finally:
                session.close()

        threads = [
            threading.Thread(target=attempt, args=("RESOLVING",)),
            threading.Thread(target=attempt, args=("CANCELLED",)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)

        if sorted(outcomes) == ["ok", "rejected"]:
            with factory() as session:
                assert session.get(AutomationRun, run_id).status in ("RESOLVING", "CANCELLED")
            return
    pytest.fail(f"expected exactly one winner per race, got {outcomes}")
