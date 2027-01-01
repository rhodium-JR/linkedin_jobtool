"""Preparation controls and immutable plan presentation."""
from __future__ import annotations

from pathlib import Path
from dataclasses import replace
from PySide6.QtCore import Signal
from PySide6.QtWidgets import (QCheckBox, QFormLayout, QFileDialog, QHBoxLayout, QLabel,
    QLineEdit, QScrollArea, QSpinBox, QVBoxLayout, QWidget, QPushButton)

from .qt_application_views import label, plain, combo, button, human, STAGES, meta
from .qt_screening import usage_text
from .services.application_materials import ApplicationMaterialOptions
from .services.application_config import ApplicationGenerationOptions, ApplicationOperation, ApplicationConfigurationService


def review_text(review):
    underlying = getattr(review, 'review', review)
    plan = underlying.plan
    lines = []
    for c in getattr(underlying, 'checks', ()):
        size = f" ({c.character_count:,} characters)" if c.character_count is not None else ""
        lines.append(f"{human(c.status)} — {human(c.component)}{size}: {c.message}")
    if hasattr(review, 'decisions'):
        lines.extend(f"{d.stage} {STAGES[d.stage]}: {human(d.action)} — {human(d.reason)}" for d in review.decisions)
        lines.extend(human(i) for i in review.issues)
        if review.uncertain_expenditure:
            lines.append("Earlier request expenditure is uncertain; a resume may incur new usage.")
        lines.append("Previous linked usage: " + usage_text(review.previous_usage))
    if plan is not None:
        s = plan.snapshot
        lines = [f"Application #{s.application_id} · {human(s.operation)} · {s.configuration.provider} / {s.configuration.model}",
                 f"New logical requests: {plan.logical_requests} · Maximum provider invocations: {plan.maximum_attempts}",
                 f"Matching advisory: {human(s.matching_status)}",
                 f"Selected materials: {', '.join(human(m.role) for m in s.materials.sources)}",
                 f"Evidence characters: {s.materials.character_count:,}",
                 f"Settings: {s.configuration.settings.timeout_seconds:g}s timeout, {s.configuration.settings.max_attempts} attempts; "
                 f"reasoning {s.configuration.settings.reasoning_effort or 'default'}, output limit {s.configuration.settings.max_output_tokens or 'provider default'}",
                 f"Plan fingerprint: {plan.plan_hash}", f"Configuration fingerprint: {s.configuration.configuration_hash}",
                 "Frozen inputs will be used. Actual tokens and monetary expenditure are unknown.",
                 "Stages:"] + [f"{p.stage} · {STAGES[p.stage]} · {human(p.action)} · {human(p.reason)}" for p in plan.stages] + ["", *lines]
        lines += ["", "Frozen material identities:"] + [f"{m.source_id}: {human(m.role)} ({m.origin}; {len(m.text):,} characters) - {m.content_hash}" for m in s.materials.sources]
        if hasattr(review, "source_document_id"):
            lines += [f"Annotated document #{review.source_document_id}; frozen source fingerprint: {review.source_hash}"]
    else:
        lines.insert(0, "Not ready for execution. Review the blocking conditions.")
    return "\n".join(lines)


class PreparationPane(QWidget):
    changed = Signal()

    def __init__(self, panel):
        super().__init__()
        self.panel = panel
        self.extra_files = ()
        self.style_files = ()
        self.vetted_files = ()
        outer = QVBoxLayout(self); outer.setContentsMargins(2, 2, 2, 2)
        top = QHBoxLayout()
        self.mode = combo(["Full generation", "Quick generation"])
        self.preflight = button("Preflight", panel.prepare)
        self.execute = button("Review and run", panel.confirm_execution)
        self.advanced = QPushButton("Materials / settings"); self.advanced.setCheckable(True)
        for w in (self.mode, self.preflight, self.execute, self.advanced):
            top.addWidget(w)
        outer.addLayout(top)
        self.advanced_box = QWidget()
        form = QFormLayout(self.advanced_box)
        defaults = self.configured_defaults().materials
        self.cv = QLineEdit(str(defaults.master_cv)); self.template = QLineEdit(str(defaults.cover_template))
        self.skills = QCheckBox("Include transferable skills"); self.profile = QCheckBox("Include candidate profile")
        self.prefs = QCheckBox("Include search preferences"); self.feedback = QLineEdit(str(defaults.feedback or ""))
        self.match = QCheckBox("Include selected matching advisory"); self.match.setChecked(True)
        self.model = QLineEdit(); self.model.setPlaceholderText("Configured default")
        defaults_settings = self.configured_defaults().settings
        self.timeout = QSpinBox(); self.timeout.setRange(1,900); self.timeout.setValue(int(defaults_settings.timeout_seconds))
        self.attempts = QSpinBox(); self.attempts.setRange(1,5); self.attempts.setValue(defaults_settings.max_attempts)
        self.reasoning = combo(("Provider default", "none", "minimal", "low", "medium", "high", "xhigh", "max"))
        self.output_limit = QSpinBox(); self.output_limit.setRange(0,1000000); self.output_limit.setSpecialValueText("Provider default")
        self.reasoning.setCurrentText(defaults_settings.reasoning_effort or "Provider default"); self.output_limit.setValue(defaults_settings.max_output_tokens or 0)
        self.vetted_label = label("None selected (explicit factual use)")
        self.extra_label = label("None selected"); self.style_label = label("None selected (style only)")
        def path_row(edit, title):
            row = QWidget(); box = QHBoxLayout(row); box.setContentsMargins(0,0,0,0)
            box.addWidget(edit,1)
            button("Browse…", lambda: self._choose_path(edit,title),box)
            return row
        def file_row(text, role):
            row = QWidget(); box = QHBoxLayout(row); box.setContentsMargins(0,0,0,0)
            box.addWidget(text,1); button("Select…",lambda:self._choose_files(role),box); button("Clear",lambda:self._set_files(role,()),box)
            return row
        for name,w in (("Master CV (required)",path_row(self.cv,"Select Master CV")),
                       ("Letter template (required)",path_row(self.template,"Select cover-letter template")),
                       ("Optional evidence",self.skills),("",self.profile),("",self.prefs),
                       ("Additional factual evidence",file_row(self.extra_label,"evidence")),
                       ("Vetted historical letters",file_row(self.vetted_label,"vetted")),
                       ("Style references",file_row(self.style_label,"style")),
                       ("Feedback (blank = none)",path_row(self.feedback,"Select feedback")),
                       ("Matching",self.match),("Model",self.model),("Timeout (seconds)",self.timeout),
                       ("Maximum attempts",self.attempts), ("Reasoning effort",self.reasoning), ("Output token limit",self.output_limit)):
            form.addRow(name,w)
        scroll = QScrollArea(); scroll.setWidgetResizable(True); scroll.setWidget(self.advanced_box)
        scroll.setMinimumHeight(90); scroll.setMaximumHeight(180)
        scroll.hide(); outer.addWidget(scroll); self.advanced.toggled.connect(scroll.setVisible)
        row = QHBoxLayout()
        self.guidance = plain(editable=True); self.guidance.setPlaceholderText("Optional application-specific guidance (not factual evidence)")
        self.guidance.setMaximumHeight(75); row.addWidget(self.guidance,1)
        # Retain the internal compatibility control without exposing registration.
        self.register = QCheckBox(); self.register.setChecked(True); self.register.hide()
        outer.addLayout(row)
        self.review_view = plain("Select an application and review its readiness."); outer.addWidget(self.review_view,1)
        for w in (self.mode,self.cv,self.template,self.skills,self.profile,self.prefs,self.feedback,self.match,self.model,
                  self.timeout,self.attempts,self.reasoning,self.output_limit,self.guidance,self.register):
            signal = (w.currentIndexChanged if w in (self.mode,self.reasoning) else w.textChanged if isinstance(w,(QLineEdit,type(self.guidance)))
                      else w.valueChanged if isinstance(w,QSpinBox) else w.toggled)
            signal.connect(lambda *_: self.changed.emit())

    def configured_defaults(self):
        try:
            return ApplicationConfigurationService(self.panel.window.project_root).default_options()
        except (ValueError,OSError):
            return ApplicationGenerationOptions()

    def reload_defaults(self,keys=()):
        defaults=self.configured_defaults(); m=defaults.materials; s=defaults.settings
        for key,widget,value in (("APPLICATION_MASTER_CV",self.cv,str(m.master_cv)),("APPLICATION_COVER_TEMPLATE",self.template,str(m.cover_template)),("APPLICATION_FEEDBACK",self.feedback,str(m.feedback or ""))):
            if key in keys:widget.setText(value)
        if "APPLICATION_TIMEOUT_SECONDS" in keys:self.timeout.setValue(int(s.timeout_seconds))
        if "APPLICATION_MAX_ATTEMPTS" in keys:self.attempts.setValue(s.max_attempts)
        if "APPLICATION_REASONING_EFFORT" in keys:self.reasoning.setCurrentText(s.reasoning_effort or "Provider default")
        if "APPLICATION_MAX_OUTPUT_TOKENS" in keys:self.output_limit.setValue(s.max_output_tokens or 0)
        if "APPLICATION_MODEL" in keys:self.model.clear()

    def _choose_path(self, edit, title):
        path,_=self.panel.dialog(QFileDialog.getOpenFileName,self,title,str(self.panel.window.project_root),"Materials (*.tex *.txt *.md);;All files (*)",declined=("",""))
        if path:
            edit.setText(path)

    def _choose_files(self, role):
        title = {"style":"Select style references", "vetted":"Select explicitly vetted factual historical letters", "evidence":"Select additional factual evidence"}[role]
        paths,_=self.panel.dialog(QFileDialog.getOpenFileNames,self,title,
                                            str(self.panel.window.project_root / self.configured_defaults().materials.historical_directory if role in {"style","vetted"} else self.panel.window.project_root),"Materials (*.tex *.txt *.md)",declined=([],""))
        if paths:
            self._set_files(role,tuple(Path(p) for p in paths))

    def _set_files(self,role,files):
        if role == "style":
            self.style_files=files; self.style_label.setText(f"{len(files)} style file(s)")
        elif role == "vetted":
            self.vetted_files=files; self.vetted_label.setText(f"{len(files)} vetted factual letter(s)")
        else:
            self.extra_files=files; self.extra_label.setText(f"{len(files)} factual file(s)")
        self.changed.emit()

    def options(self):
        defaults = ApplicationConfigurationService(self.panel.window.project_root).default_options()
        materials = replace(defaults.materials, master_cv=Path(self.cv.text()), cover_template=Path(self.template.text()),
            include_transferable_skills=self.skills.isChecked(), include_candidate_profile=self.profile.isChecked(),
            include_search_preferences=self.prefs.isChecked(), supplementary_files=self.extra_files, style_letters=self.style_files,
            vetted_factual_letters=self.vetted_files,
            feedback=Path(self.feedback.text()) if self.feedback.text().strip() else None,
            guidance_text=self.guidance.toPlainText().strip() or None)
        return replace(defaults, operation=ApplicationOperation.FULL if self.mode.currentIndex()==0 else ApplicationOperation.QUICK,
            materials=materials, include_matching_advisory=self.match.isChecked(), model=self.model.text().strip() or None,
            settings=replace(defaults.settings,timeout_seconds=self.timeout.value(),max_attempts=self.attempts.value(),
                reasoning_effort=self.reasoning.currentText() if self.reasoning.currentIndex() else None,
                max_output_tokens=self.output_limit.value() or None))
