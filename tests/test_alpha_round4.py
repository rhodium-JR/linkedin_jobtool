"""Round 4 regression: application folders and recruitment, synthetic only."""
from datetime import date
from pathlib import Path
import json
import tempfile

import pytest

from jobtool import data
from jobtool.services.application_artifacts import ApplicationArtifactStore, StorageError
from jobtool.services.application_workspace import ApplicationWorkspace
from jobtool.services.application_config import ApplicationGenerationOptions, ApplicationOperation
from jobtool.services.application_generation import PublicationStatus
from jobtool.services.applications import ApplicationService, EventType, RecruitmentStatus, ApplicationError
from jobtool.services.recruitment_progress import two_months_after
from test_application_preparation import project
from test_ai_application import Provider
from test_application_execution import execute


@pytest.fixture
def workspace(project, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-key")
    db = project / "canonical.sqlite3"
    data.initialize(db)
    provider = Provider()
    with tempfile.TemporaryDirectory(prefix="r4-", dir=Path.home() / "AppData/Local/Temp") as location:
        root = Path(location)
        default = root / "Applications"
        preferred = root / "CV 2026"
        preferred.mkdir()
        service = ApplicationWorkspace(db, project, output_root=default, provider_factory=lambda: provider)
        yield service, provider, root, preferred


def vacancy(service, company="Siemens", title="Research Scientist", description="Original\nline 2: µ material.\n"):
    with data.connect(service.apps.database_path) as db:
        return db.execute("INSERT INTO jobs(company,title,location,url,description,first_seen) VALUES(?,?,?,?,?,?)",
            (company,title,"Berlin","https://example.test/vacancy",description,"2025-01-04")).lastrowid


def test_new_vacancy_readable_snapshot_and_collisions(workspace):
    service, provider, root, preferred = workspace
    service.folders.save_parent(preferred)
    job = vacancy(service, company="Sïemens", title="Research: Scientist")
    unrelated = preferred / "(Sïemens) Research_ Scientist"
    unrelated.mkdir()
    (unrelated / "old.txt").write_text("keep")
    review = service.vacancy_review(job)
    first = service.create_vacancy(review)
    assert first.folder.code == "exported", first.folder.detail
    folder = first.folder.path
    assert folder.name == "(Sïemens) Research_ Scientist (2)"
    assert folder.parent == preferred
    marker = json.loads((folder / "identity.json").read_text(encoding="utf-8"))
    assert marker["storage_key"] == first.record.storage_key
    assert marker["application_id"] == first.record.id
    exported = folder / "Job_Description.txt"
    raw = exported.read_bytes()
    assert b"Scraped date: 2025-01-04" in raw
    assert raw.endswith("Original\nline 2: µ material.\n".encode())
    with data.connect(service.apps.database_path) as db:
        db.execute("UPDATE jobs SET description='New vacancy',first_seen='2025-02-02' WHERE id=?", (job,))
    assert service.prepare_folder(first.record.id).code == "unchanged"
    assert exported.read_bytes() == raw
    exported.write_bytes(b"user edit")
    assert service.prepare_folder(first.record.id).code == "preserved"
    assert exported.read_bytes() == b"user edit"
    second = service.create_vacancy(service.vacancy_review(job))
    assert second.folder.path.name.endswith("(3)")
    assert first.record.storage_key != second.record.storage_key
    assert (unrelated / "old.txt").read_text() == "keep"
    assert not provider.calls


def test_parent_preference_existing_directories_and_generation(workspace):
    service, provider, root, preferred = workspace
    # Existing identity-prefix directory remains at the original default root.
    old = service.apps.create_manual(company="Legacy", title="Role", description="Old")
    old_path = ApplicationArtifactStore(service.folders.default).application_directory(old, create=True)
    service.folders.save_parent(preferred)
    assert service.prepare_folder(old.id).path == old_path
    new = service.create_vacancy(service.vacancy_review(vacancy(service)))
    assert new.folder.path.parent == preferred
    alternative = root / "Other"; alternative.mkdir()
    service.folders.save_parent(alternative)
    reopened = ApplicationWorkspace(service.apps.database_path, service.root, output_root=service.folders.default,
                                    provider_factory=lambda: provider)
    assert reopened.folders.preferred_parent() == alternative
    assert reopened.prepare_folder(new.record.id).path == new.folder.path
    assert reopened.prepare_folder(old.id).path == old_path
    later = reopened.create_vacancy(reopened.vacancy_review(vacancy(reopened, title="Other")))
    assert later.folder.path.parent == alternative
    review = reopened.preflight(new.record.id, ApplicationGenerationOptions(operation=ApplicationOperation.QUICK))
    assert review.plan, review.readiness.checks
    result = execute(reopened.generation, review.plan)
    assert result.durable and result.provider_invocations == 5, result.issues
    registered = reopened.documents.register_generated(new.record.id,result.execution_id)
    assert registered.complete
    tex = next(d.document for d in registered.documents if d.document.document_type == "cv")
    report = reopened.documents.inspect(new.record.id,tex.id)
    assert report.path.is_relative_to(new.folder.path / "documents")
    working = reopened.working.create(new.record.id,tex.id)
    assert working.path.name == "CV.tex" and working.path.is_relative_to(new.folder.path)
    assert not reopened.apps.get(new.record.id).submitted
    reopened.bind_application(later.record.id)
    reopened.bind_application(new.record.id)
    assert reopened.documents.inspect(new.record.id,tex.id).path == report.path
    # Verify native opening targets the permanent association, not the new preference.
    launches = []
    reopened.external.startfile = launches.append
    assert reopened.external.open_application_folder(new.record.id).launched
    assert reopened.open_description(new.record.id).launched
    assert launches == [str(new.folder.path), str(new.folder.path / "Job_Description.txt")]


def test_missing_description_long_names_and_retry(workspace, monkeypatch):
    service, provider, root, preferred = workspace
    service.folders.save_parent(preferred)
    job = vacancy(service, company="CON", title="LPT1 / " + "Very long title " * 40, description=None)
    original = ApplicationArtifactStore._bound_directory
    def fail(self, record, *, create):
        if create:
            raise StorageError("Synthetic write failure")
        return original(self,record,create=create)
    monkeypatch.setattr(ApplicationArtifactStore,"_bound_directory",fail)
    created = service.create_vacancy(service.vacancy_review(job))
    assert created.folder.code == "partial"
    assert len(service.apps.find_for_job(job)) == 1
    reserved = service.folders.binding(created.record.id)
    monkeypatch.setattr(ApplicationArtifactStore,"_bound_directory",original)
    result = service.prepare_folder(created.record.id)
    assert result.code == "description_unavailable", result.detail
    assert result.path.name == reserved.directory
    assert "Original job description unavailable" in (result.path/"Job_Description.txt").read_text(encoding="utf-8")
    assert len(service.apps.find_for_job(job)) == 1
    assert not provider.calls


def submit(service, day="2024-01-31", **kwargs):
    app = service.apps.create_manual(company="Synthetic",title="Position")
    service.apps.record_submission(app.id,day,**kwargs)
    return app.id


@pytest.mark.parametrize("start,expected", [
    (date(2024,1,31),date(2024,3,31)),(date(2024,12,31),date(2025,2,28)),
    (date(2023,12,31),date(2024,2,29)),(date(2024,2,29),date(2024,4,29)),
    (date(2024,8,31),date(2024,10,31))])
def test_calendar_boundaries(start,expected):
    assert two_months_after(start)==expected


def test_interviews_rounds_corrections_and_inactivity(workspace):
    service, _, _, _ = workspace
    apps = service.apps
    identity = submit(service)
    apps.record_recruitment_event(identity,EventType.INTERVIEW_SCHEDULED,occurred_at="2024-02-15",interview_round=1)
    apps.record_recruitment_event(identity,EventType.INTERVIEW_SCHEDULED,occurred_at="2024-02-20",interview_round=1)
    apps.record_recruitment_event(identity,EventType.INTERVIEW_COMPLETED,occurred_at="2024-02-20",interview_round=1)
    assert apps.recruitment_progress(identity,today=date(2024,4,19)).inactive is None
    progress = apps.recruitment_progress(identity,today=date(2024,4,20))
    assert progress.interview_round == 1 and progress.interview_state == "completed"
    assert progress.inactive.last_activity == date(2024,2,20)
    event = apps.event_history(identity)[-1]
    apps.correct_interview_round(identity,event.id,2,reason="Correct round")
    assert apps.recruitment_progress(identity,today=date(2024,4,20)).interview_round == 2
    assert json.loads(apps.event_history(identity)[-1].metadata_json)["previous_round"] == 1
    assert apps.apply_inactivity((progress.inactive,),today=date(2024,4,20)) == ((),(identity,))
    refreshed=apps.recruitment_progress(identity,today=date(2024,4,20)).inactive
    assert apps.apply_inactivity((refreshed,),today=date(2024,4,20)) == ((identity,),())
    assert apps.get(identity).status is RecruitmentStatus.NO_RESPONSE
    history=apps.event_history(identity)[-1]
    assert history.actual_occurred_at is None and json.loads(history.metadata_json)["last_activity_date"] == "2024-02-20"
    assert apps.recruitment_progress(identity).inferred_no_response
    apps.record_recruitment_event(identity,EventType.RESPONSE,occurred_at="2024-04-21")
    assert apps.get(identity).status is RecruitmentStatus.APPLIED
    assert not apps.recruitment_progress(identity).inferred_no_response


def test_exclusions_bulk_review_no_automatic_changes(workspace):
    service, _, _, _ = workspace
    apps=service.apps
    today=date(2024,6,1)
    eligible=submit(service); excluded=submit(service)
    unknown=submit(service,None,historical_unknown=True)
    future=submit(service); ongoing=submit(service); rejected=submit(service); offer=submit(service)
    withdrawn=submit(service); unspecified=submit(service); archived=submit(service)
    apps.record_recruitment_event(future,EventType.INTERVIEW_SCHEDULED,occurred_at="2024-06-02",interview_round=4)
    apps.record_recruitment_event(ongoing,EventType.RESPONSE,occurred_at="2024-02-01",ongoing=True)
    apps.record_recruitment_event(rejected,EventType.REJECTION,occurred_at="2024-02-01")
    apps.record_recruitment_event(offer,EventType.OFFER,occurred_at="2024-02-01")
    apps.record_recruitment_event(withdrawn,EventType.WITHDRAWAL,occurred_at="2024-02-01")
    apps.record_recruitment_event(unspecified,EventType.INTERVIEW_COMPLETED,occurred_at=None)
    apps.set_archived(archived,True)
    apps.update_notes(eligible,"Not a recruitment activity")
    rows=apps.list_summaries(include_archived=True,metadata_only=True,recruitment_details=True,today=today)
    candidates={r.application.id:r.recruitment.inactive for r in rows if r.recruitment.inactive}
    assert set(candidates)=={eligible,excluded}
    assert apps.get(eligible).status is RecruitmentStatus.APPLIED
    assert apps.apply_inactivity((candidates[eligible],),today=today)==((eligible,),())
    assert apps.get(excluded).status is RecruitmentStatus.APPLIED
    assert apps.get(rejected).status is RecruitmentStatus.REJECTED
    assert not apps.recruitment_progress(rejected).inferred_no_response

def test_future_schedule_rescheduled_and_completed_same_round(workspace):
    service, _, _, _ = workspace
    apps=service.apps
    identity=submit(service)
    apps.record_recruitment_event(identity,EventType.INTERVIEW_SCHEDULED,occurred_at="2024-07-01",interview_round=3)
    assert apps.recruitment_progress(identity,today=date(2024,6,1)).inactive is None
    apps.record_recruitment_event(identity,EventType.INTERVIEW_SCHEDULED,occurred_at="2024-03-30",interview_round=3)
    apps.record_recruitment_event(identity,EventType.INTERVIEW_COMPLETED,occurred_at="2024-03-30",interview_round=3)
    progress=apps.recruitment_progress(identity,today=date(2024,6,1))
    assert progress.interview_round==3 and progress.interview_state=="completed"
    assert progress.inactive.last_activity==date(2024,3,30)


def test_lost_managed_folder_requires_recovery(workspace):
    service, provider, root, preferred=workspace
    service.folders.save_parent(preferred)
    created=service.create_vacancy(service.vacancy_review(vacancy(service)))
    plan=service.preflight(created.record.id,ApplicationGenerationOptions(operation=ApplicationOperation.QUICK)).plan
    result=execute(service.generation,plan)
    assert result.durable
    moved=created.folder.path.with_name("Synthetic moved folder")
    created.folder.path.rename(moved)
    assert service.prepare_folder(created.record.id).code=="partial"
    assert not created.folder.path.exists()
    review=service.preflight(created.record.id,ApplicationGenerationOptions(operation=ApplicationOperation.QUICK))
    assert review.plan is None
    assert moved.exists()


from test_ui_applications import desktop_app
from test_ui_filtering import wait_idle, add_job


def test_native_application_folder_and_bulk_review(desktop_app, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    window, provider, apps, original=desktop_app
    panel=window.applications_panel
    monkeypatch.setattr("jobtool.qt_applications.form_dialog",lambda *a,**k:True)
    window.open_application_for_job(add_job(window,"Readable folder role"))
    wait_idle(window)
    created=panel.detail.record
    assert (panel.service.documents.folder(created.id)/"Job_Description.txt").is_file()
    assert not provider.calls
    first=apps.create_manual(company="Old A",title="Inactive")
    second=apps.create_manual(company="Old B",title="Inactive")
    for record in (first,second):
        apps.record_submission(record.id,"2024-01-01")
    panel.refresh(); wait_idle(window)
    window.resize(820,600); window.show(); QApplication.processEvents(); wait_idle(window)
    assert window.width()==820 and window.height()==600
    assert panel.folder_parent.isVisible() and panel.open_folder_button.isVisible()
    assert panel.inactive_button.isVisible() and "(2)" in panel.inactive_button.text()
    for button in (panel.folder_parent,panel.open_folder_button,panel.inactive_button):
        assert window.rect().contains(button.mapTo(window,button.rect().bottomRight()))
    panel.filters_button.setChecked(True); QApplication.processEvents()
    assert window.width()==820 and window.height()==600
    panel.filters_button.setChecked(False)
    def review(parent,title,fields,**kwargs):
        assert title=="Review inactive applications"
        listing=fields[0][1]
        assert listing.count()==2
        listing.item(1).setCheckState(Qt.CheckState.Unchecked)
        return True
    monkeypatch.setattr("jobtool.qt_applications.form_dialog",review)
    panel.inactive_button.click(); wait_idle(window)
    assert sum(apps.get(i).status is RecruitmentStatus.NO_RESPONSE for i in (first.id,second.id))==1
    panel.status_filter.setCurrentText("Presumed unsuccessful"); wait_idle(window)
    assert panel.table.rowCount()==1
    assert panel.table.item(0,5).text()=="No response — presumed unsuccessful"
