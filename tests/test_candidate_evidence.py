from dataclasses import FrozenInstanceError, replace
import os
from pathlib import Path
import re

import pytest

from jobtool.services.candidate_evidence import (
    CandidateEvidenceError, CandidateEvidenceService, EvidenceDocument, EvidenceOptions, EvidenceStatus, SourceOrigin,
    EVIDENCE_FINGERPRINT_VERSION, LARGE_TEXT_CHARACTERS, MAX_TEXT_BYTES, canonical_json, text_fingerprint,
)


ROOT = Path(__file__).resolve().parents[1]
PROFILE_TEXT = "Synthetic research experience\n  Evidence: measured optical properties.\nÄnderung\n"
CV_TEXT = r"\section{Research} Synthetic technical methods and \textbf{measurement}."
SKILLS_TEXT = "Synthetic analysis skills\n- evidence from a documented experiment.\n"


def write(root, relative, text):
    p = root / relative
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        p.write_bytes(text)
    else:
        p.write_text(text, encoding="utf-8")
    return p


@pytest.fixture
def evidence_root(tmp_path):
    write(tmp_path, "prompts/Candidate_Profile.txt", PROFILE_TEXT)
    write(tmp_path, "My_Profile/Master_CV.tex", CV_TEXT)
    write(tmp_path, "My_Profile/Transferable_Skills_Evidence_Bank.txt", SKILLS_TEXT)
    return tmp_path


def test_default_compact_evidence_and_diagnostics(evidence_root, monkeypatch):
    original = Path.open
    opened = []

    def traced(path, *args, **kwargs):
        opened.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", traced)
    readiness = CandidateEvidenceService(evidence_root).inspect()
    assert readiness.ready
    snapshot = readiness.snapshot
    assert [report.status for report in readiness.reports] == [EvidenceStatus.VALID, EvidenceStatus.DISABLED, EvidenceStatus.DISABLED]
    assert snapshot.source_count == 1
    assert snapshot.character_count == len(PROFILE_TEXT)
    assert snapshot.input_values() == [{"source_id": "candidate_profile", "role": "candidate_profile", "text": PROFILE_TEXT}]
    assert opened.count(evidence_root / "prompts/Candidate_Profile.txt") == 1
    assert not any(path.name in {"Master_CV.tex", "Transferable_Skills_Evidence_Bank.txt"} for path in opened)
    assert len(snapshot.provenance.sources) == 3
    assert all(item.content_fingerprint is None for item in snapshot.provenance.sources if not item.included)
    assert PROFILE_TEXT not in repr(snapshot) and str(evidence_root) not in repr(readiness)
    assert re.fullmatch(r"[a-f0-9]{64}", snapshot.provenance.fingerprint)
    assert snapshot.provenance.fingerprint == text_fingerprint(canonical_json({
        "version": EVIDENCE_FINGERPRINT_VERSION, "sources": snapshot.input_values(),
    }))


def test_enabled_sources_order_and_formats(evidence_root):
    service = CandidateEvidenceService(evidence_root)
    snapshot = service.load(EvidenceOptions(include_master_cv=True, include_transferable_skills=True))
    assert [doc.source_id for doc in snapshot.documents] == ["candidate_profile", "master_cv", "transferable_skills"]
    assert [doc.text for doc in snapshot.documents] == [PROFILE_TEXT, CV_TEXT, SKILLS_TEXT]
    assert all(item.included for item in snapshot.provenance.sources)
    assert snapshot.character_count == sum(map(len, (PROFILE_TEXT, CV_TEXT, SKILLS_TEXT)))
    assert all(doc.content_fingerprint == text_fingerprint(doc.text) for doc in snapshot.documents)
    with pytest.raises(FrozenInstanceError):
        snapshot.documents[0].text = "Changed"
    values = snapshot.input_values()
    values[0]["text"] = "Changed"
    assert snapshot.documents[0].text == PROFILE_TEXT


@pytest.mark.parametrize("filename,contents,status", [
    ("prompts/Candidate_Profile.txt", "", EvidenceStatus.INVALID_CONTENT),
    ("prompts/Candidate_Profile.txt", " \n\t ", EvidenceStatus.INVALID_CONTENT),
    ("prompts/Candidate_Profile.txt", b"\xff", EvidenceStatus.INVALID_ENCODING),
    ("prompts/Candidate_Profile.txt", "Candidate\x00evidence", EvidenceStatus.INVALID_CONTENT),
    ("prompts/Candidate_Profile.txt", "----", EvidenceStatus.INVALID_CONTENT),
    ("prompts/Candidate_Profile.txt", "Candidate profile template\nEdited synthetic example", EvidenceStatus.TEMPLATE),
    ("prompts/Candidate_Profile.txt", "Candidate Profile (Template)\nSynthetic content", EvidenceStatus.TEMPLATE),
])
def test_invalid_local_does_not_fall_back(tmp_path, filename, contents, status):
    write(tmp_path, "examples/prompts/Candidate_Profile.txt", "Example profile with fictional data")
    path = write(tmp_path, filename, contents)
    before = path.read_bytes()
    service = CandidateEvidenceService(tmp_path)
    readiness = service.inspect()
    assert not readiness.ready and readiness.reports[0].status is status
    assert readiness.reports[0].origin is SourceOrigin.LOCAL
    with pytest.raises(CandidateEvidenceError) as error:
        service.load()
    assert str(path) not in str(error.value)
    assert path.read_bytes() == before


def test_missing_example_and_explicit_precedence(tmp_path):
    service = CandidateEvidenceService(tmp_path)
    assert service.inspect().reports[0].status is EvidenceStatus.MISSING
    example = write(tmp_path, "examples/prompts/Candidate_Profile.txt", "Synthetic fictional profile for test")
    readiness = service.inspect()
    assert not readiness.ready and readiness.reports[0].status is EvidenceStatus.BUNDLED_EXAMPLE
    assert readiness.reports[0].origin is SourceOrigin.EXAMPLE
    local = write(tmp_path, "prompts/Candidate_Profile.txt", PROFILE_TEXT)
    assert service.load().documents[0].text == PROFILE_TEXT
    override = write(tmp_path, "custom/profile.txt", "Deliberately selected synthetic evidence.")
    assert service.load(EvidenceOptions(candidate_profile=Path("custom/profile.txt"))).documents[0].text == override.read_text(encoding="utf-8")
    assert service.inspect(EvidenceOptions(candidate_profile=example)).reports[0].status is EvidenceStatus.BUNDLED_EXAMPLE
    assert service.inspect(EvidenceOptions(candidate_profile=Path("unavailable.txt"))).reports[0].status is EvidenceStatus.MISSING
    assert local.read_text(encoding="utf-8") == PROFILE_TEXT
    copied = write(tmp_path, "prompts/Candidate_Profile.txt", example.read_text(encoding="utf-8") + "\n")
    assert service.inspect().reports[0].status is EvidenceStatus.EXAMPLE_COPY
    assert copied.is_file()


def test_example_name_alone_does_not_reject_actual_configured_text(tmp_path):
    profile = "Synthetic candidate John Smith. Documented laboratory measurement and analysis."
    write(tmp_path, "prompts/Candidate_Profile.txt", profile)
    assert CandidateEvidenceService(tmp_path).load().documents[0].text == profile


def test_direct_evidence_contract_rejects_recognised_example_and_template(evidence_root):
    example = (ROOT / "examples/prompts/Candidate_Profile.txt").read_text(encoding="utf-8")
    for text in (example, "Candidate profile template\nSynthetic content"):
        with pytest.raises(CandidateEvidenceError):
            EvidenceDocument("candidate_profile", "candidate_profile", text)
    actual = CandidateEvidenceService(evidence_root).load()
    report = replace(actual.reports[0], origin=SourceOrigin.EXAMPLE)
    with pytest.raises(ValueError):
        replace(actual, reports=(report, *actual.reports[1:]))


@pytest.mark.parametrize("source,destination,options,index", [
    ("examples/prompts/Candidate_Profile.txt", "prompts/Candidate_Profile.txt", EvidenceOptions(), 0),
    ("defaults/example_profile/Master_CV.tex", "My_Profile/Master_CV.tex", EvidenceOptions(include_master_cv=True), 1),
    ("defaults/example_profile/Transferable_Skills_Evidence_Bank.txt",
     "My_Profile/Transferable_Skills_Evidence_Bank.txt", EvidenceOptions(include_transferable_skills=True), 2),
])
def test_shipped_example_copy_recognised_without_example_folder(evidence_root, source, destination, options, index):
    text = (ROOT / source).read_text(encoding="utf-8-sig")
    write(evidence_root, destination, ("\ufeff" + text.replace("\n", "\r\n")).encode("utf-8"))
    readiness = CandidateEvidenceService(evidence_root).inspect(options)
    assert readiness.reports[index].status is EvidenceStatus.EXAMPLE_COPY
    assert not readiness.ready


def test_unreadable_local_file_does_not_fallback(evidence_root, monkeypatch):
    write(evidence_root, "examples/prompts/Candidate_Profile.txt", "Synthetic example")
    real_open = Path.open
    local = evidence_root / "prompts/Candidate_Profile.txt"

    def denied(path, *args, **kwargs):
        if path == local:
            raise PermissionError("synthetic private path or detail")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", denied)
    readiness = CandidateEvidenceService(evidence_root).inspect()
    assert readiness.reports[0].status is EvidenceStatus.UNREADABLE
    assert "private" not in readiness.reports[0].message


def test_optional_invalid_missing_unsupported_and_disabled(evidence_root):
    service = CandidateEvidenceService(evidence_root)
    write(evidence_root, "My_Profile/Master_CV.tex", b"\xff")
    assert service.inspect().ready
    assert service.inspect(EvidenceOptions(include_master_cv=True)).reports[1].status is EvidenceStatus.INVALID_ENCODING
    assert service.inspect(EvidenceOptions(include_master_cv=True, master_cv=Path("missing.tex"))).reports[1].status is EvidenceStatus.MISSING
    assert service.inspect(EvidenceOptions(include_master_cv=True, master_cv=Path("other.pdf"))).reports[1].status is EvidenceStatus.UNSUPPORTED_FORMAT
    assert service.inspect(EvidenceOptions(include_transferable_skills=True, transferable_skills=Path("missing.txt"))).reports[2].status is EvidenceStatus.MISSING
    assert service.inspect(EvidenceOptions(master_cv=Path("other.pdf"))).ready
    assert service.inspect(EvidenceOptions(candidate_profile=Path("candidate.docx"))).reports[0].status is EvidenceStatus.UNSUPPORTED_FORMAT


def test_effective_fingerprint_changes_only_for_included_data(evidence_root):
    service = CandidateEvidenceService(evidence_root)
    original = service.load()
    assert original.provenance == service.load().provenance
    p = write(evidence_root, "My_Profile/Master_CV.tex", "Synthetic changed optional content")
    assert original.provenance == service.load().provenance
    enabled = service.load(EvidenceOptions(include_master_cv=True))
    assert enabled.provenance.fingerprint != original.provenance.fingerprint
    write(evidence_root, "My_Profile/Master_CV.tex", CV_TEXT)
    assert service.load(EvidenceOptions(include_master_cv=True)).provenance != enabled.provenance
    assert enabled.documents[1].text == "Synthetic changed optional content"
    relocated = write(evidence_root, "other/profile.txt", PROFILE_TEXT)
    assert original.provenance == service.load(EvidenceOptions(candidate_profile=relocated)).provenance
    os.utime(relocated, (1000000000, 1000000000))
    assert original.provenance == service.load(EvidenceOptions(candidate_profile=relocated)).provenance
    write(evidence_root, "prompts/Candidate_Profile.txt", PROFILE_TEXT + "New evidence")
    assert original.provenance != service.load().provenance
    assert original.documents[0].text == PROFILE_TEXT


def test_order_roles_and_line_endings_fingerprint(evidence_root):
    service = CandidateEvidenceService(evidence_root)
    options = EvidenceOptions(include_master_cv=True, include_transferable_skills=True)
    original = service.load(options)
    write(evidence_root, "prompts/Candidate_Profile.txt", ("\ufeff" + PROFILE_TEXT.replace("\n", "\r\n")).encode("utf-8"))
    assert service.load(options).provenance == original.provenance
    reordered = replace(original, documents=(original.documents[0], original.documents[2], original.documents[1]))
    assert reordered.provenance.fingerprint != original.provenance.fingerprint
    changed = replace(original, documents=(original.documents[0], replace(original.documents[1], role="scientific_cv"), original.documents[2]),
                      reports=(original.reports[0], replace(original.reports[1], role="scientific_cv"), original.reports[2]))
    assert changed.provenance.fingerprint != original.provenance.fingerprint


def test_large_evidence_and_privacy_warning(tmp_path):
    source = "Synthetic " + "x" * LARGE_TEXT_CHARACTERS + " contact example@synthetic.invalid"
    path = write(tmp_path, "prompts/Candidate_Profile.txt", source)
    readiness = CandidateEvidenceService(tmp_path).inspect()
    assert readiness.ready and readiness.snapshot.documents[0].text == source
    assert len(readiness.reports[0].warnings) == 2
    assert "example@synthetic.invalid" not in repr(readiness)
    assert path.read_text(encoding="utf-8") == source
    path.write_bytes(b"x" * (MAX_TEXT_BYTES + 1))
    readiness = CandidateEvidenceService(tmp_path).inspect()
    assert readiness.reports[0].status is EvidenceStatus.TOO_LARGE and not readiness.ready
