"""Local, workflow-specific readiness and minimal service verification evidence."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
from tempfile import NamedTemporaryFile

from .services.ai_screening_config import AIScreeningConfigService, OpenAIConfigurationSource
from .services.filter_config import FilterConfigService
from .services.matching_config import MatchingConfigService, MatchingOptions
from .services.application_config import (ApplicationConfigurationService, ApplicationGenerationConfigSnapshot,
    DEFAULT_APPLICATION_MODEL, DEFAULT_APPLICATION_SETTINGS)
from .services.application_materials import MaterialRole
from .services.application_prompts import PROMPT_CONTRACTS, inspect_prompts

WORKFLOWS = {"scraping", "screening", "matching", "application"}
BLOCKING = {"authentication", "configuration", "billing"}
OUTCOMES = {"verified", *BLOCKING}
METADATA_NAME = "workspace-readiness.json"
_DIGEST = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class Check:
    name: str
    state: str
    detail: str
    required: bool = True
    config_identity: str | None = None


def aggregate(checks):
    states = {c.state for c in checks if c.required}
    if "Red" in states:
        return "Red", "Setup incomplete"
    if not states or "Amber" in states:
        return "Amber", "Files ready" if states else "Checking setup"
    return "Green", "Ready"


def identity(*values):
    # Store only a digest of configuration metadata, never input bodies or credentials.
    return hashlib.sha256(json.dumps(values, sort_keys=True, default=str,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def ai_identity(config, *, extra=None):
    return identity(config.provider, config.model, asdict(config.connection), asdict(config.settings), extra)


def screening_identity(config):
    return ai_identity(config, extra=config.fingerprint)


def matching_identity(config):
    return ai_identity(config, extra=asdict(config.provenance))


def application_catalog(root):
    prompts, checks = inspect_prompts(root, tuple(PROMPT_CONTRACTS))
    hashes = {p.contract.stage: p.instruction_hash for p in prompts}
    return hashes, identity(hashes, [(c.component, c.status.value) for c in checks])


def application_material_identity(materials):
    return materials.dimension_hash(MaterialRole.MASTER_CV, MaterialRole.TEMPLATE)


def application_identity(config, catalog, materials):
    return ai_identity(config, extra=(config.configuration_hash, catalog, application_material_identity(materials)))


def scraping_identity(profile, searches):
    return identity(str(Path(profile).resolve()), [asdict(s) for s in searches])


class VerificationStore:
    """Atomic, versioned local metadata. Credential continuity is session-only."""
    def __init__(self, path):
        self.path = Path(path)
        self._salt = secrets.token_bytes(32)
        self._session = {}
        self._observed_credentials = {}
        self._records = None

    def credential_token(self, key):
        # Per-process keyed digest stays in memory; never write it to disk.
        if not isinstance(key, str) or not key.strip():
            return None
        return hmac.new(self._salt, key.encode("utf-8"), hashlib.sha256).digest()

    def current_token(self, root):
        try:
            return self.credential_token(OpenAIConfigurationSource(root).resolve_api_key())
        except (ValueError, OSError):
            return None

    def observe_credentials(self, token):
        for workflow in WORKFLOWS - {"scraping"}:
            self._observed_credentials.setdefault(workflow, token)

    def capture_resolver(self, resolver, captured):
        def resolve():
            key = resolver()
            captured[:] = [self.credential_token(key)]
            return key
        return resolve

    def _load(self):
        if self._records is not None:
            return self._records
        self._records = {}
        try:
            with self.path.open("rb") as stream:
                data = json.loads(stream.read(16385))
            if not isinstance(data, dict) or data.get("version") != 1:
                return self._records
            for name, item in data.get("workflows", {}).items():
                if (name in WORKFLOWS and isinstance(item, dict)
                        and item.get("outcome") in OUTCOMES
                        and isinstance(item.get("identity"), str) and _DIGEST.fullmatch(item["identity"])
                        and isinstance(item.get("at"), str)):
                    stamp = datetime.fromisoformat(item["at"])
                    if stamp.tzinfo is not None:
                        self._records[name] = {k: item[k] for k in ("identity", "outcome", "at")}
        except (OSError, ValueError, TypeError, AttributeError, RecursionError):
            self._records = {}
        return self._records

    def record(self, workflow, config_identity, outcome, *, token=None, trusted=False):
        if not trusted or workflow not in WORKFLOWS or outcome not in OUTCOMES or not isinstance(config_identity, str) or not _DIGEST.fullmatch(config_identity):
            return
        records = self._load()
        item = {"identity": config_identity, "outcome": outcome,
                "at": datetime.now(timezone.utc).isoformat()}
        records[workflow] = item
        self._session[workflow] = (config_identity, outcome, token)
        if token is not None:
            self._observed_credentials[workflow] = token
        # A failed metadata write must never fail a completed job/application.
        temp = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent,
                                    prefix="workspace-readiness-", suffix=".tmp", delete=False) as f:
                temp = Path(f.name)
                json.dump({"version": 1, "workflows": records}, f)
            os.replace(temp, self.path)
        except OSError:
            if temp is not None:
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    pass

    def record_ai(self, workflow, config_identity, summary, *, token=None, trusted=False):
        """Only validated new responses count; local reuse and attempts do not."""
        if not trusted or summary is None:
            return
        categories = {getattr(issue, "category", issue) for issue in summary.issues}
        # Application stage accounting carries sanitised error codes as well.
        for stage in getattr(summary, "stages", ()):
            categories.add(stage.issue)
            categories.update(r.error_code for r in stage.accounting.request_usage)
        failure = next((kind for kind in ("authentication", "configuration", "billing") if kind in categories), None)
        if failure:
            self.record(workflow, config_identity, failure, token=token, trusted=True)
        elif token is not None and summary.usage.successful_responses > 0:
            self.record(workflow, config_identity, "verified", token=token, trusted=True)

    def check(self, workflow, name, config_identity, *, token=None):
        entry = self._load().get(workflow)
        # Remember the first observed credential in this process, not on disk.
        # Even a previously verified configuration detects a key change in-session.
        changed = False
        if workflow != "scraping" and token is not None:
            initial = self._observed_credentials.setdefault(workflow, token)
            changed = initial != token
        if not entry:
            return Check(name, "Amber", "Present but untested", config_identity=config_identity)
        if entry["identity"] != config_identity:
            return Check(name, "Amber", "Configuration changed; verification required", config_identity=config_identity)
        if changed and entry["outcome"] != "configuration":
            return Check(name, "Amber", "Credentials changed during this session; verification required", config_identity=config_identity)
        current = self._session.get(workflow)
        same_session = (current is not None and current[:2] == (config_identity, entry["outcome"])
                        and (workflow == "scraping" or token is not None and current[2] == token))
        date = entry["at"][:10]
        if entry["outcome"] != "verified":
            return Check(name, "Red", f"Known failure: {entry['outcome']} ({date}); "
                         + ("current session" if same_session else "last recorded outcome, not retested"),
                         config_identity=config_identity)
        if workflow != "scraping" and token is None:
            return Check(name, "Red", "API credentials missing or invalid", config_identity=config_identity)
        if same_session:
            return Check(name, "Green", f"Ready and verified ({date}) — current session", config_identity=config_identity)
        limitation = ("browser session not rechecked" if workflow == "scraping" else
                      "credential changes across restarts cannot be detected safely")
        return Check(name, "Green", f"Previously verified ({date}); last known working, not tested this session; {limitation}",
                     config_identity=config_identity)


def readiness(root, store, *, database_ready, matching_options=MatchingOptions()):
    """Read independently validated local configuration; never contact a service."""
    from profile_config import resolve_linkedin_profile_dir
    from .services.search_config import SearchConfigService

    root = Path(root)
    checks = [Check("Local database", "Green" if database_ready else "Red",
                    "Validated canonical database" if database_ready else "Database unavailable or not yet validated")]
    try:
        searches = SearchConfigService(root).load()
        profile = resolve_linkedin_profile_dir(root)
        if not searches or (profile.exists() and not profile.is_dir()):
            raise ValueError
        if not profile.exists():
            checks.append(Check("LinkedIn scraping", "Amber", "Browser profile not yet created; first sign-in required"))
        else:
            checks.append(store.check("scraping", "LinkedIn scraping", scraping_identity(profile, searches)))
    except (ValueError, OSError, RuntimeError):
        checks.append(Check("LinkedIn scraping", "Red", "Missing or invalid search configuration/browser profile"))
    try:
        FilterConfigService(root).load()
        checks.append(Check("Basic filter terms", "Green", "Local rules validated"))
    except (ValueError, OSError):
        checks.append(Check("Basic filter terms", "Red", "Missing or invalid filter terms"))
    token = store.current_token(root)
    store.observe_credentials(token)
    try:
        config = AIScreeningConfigService(root).load()
        if token is None:
            checks.append(Check("AI screening", "Red", "API credentials missing or invalid"))
        else:
            checks.append(store.check("screening", "AI screening", screening_identity(config), token=token))
    except (ValueError, OSError):
        checks.append(Check("AI screening", "Red", "Missing or invalid screening configuration"))
    try:
        matching = MatchingConfigService(root).inspect(matching_options)
        if matching.snapshot is None or token is None:
            checks.append(Check("Matching", "Red", "Missing or invalid matching configuration, candidate evidence or credentials"))
        else:
            checks.append(store.check("matching", "Matching", matching_identity(matching.snapshot), token=token))
        for report in matching.evidence.reports:
            if report.status.value == "disabled":
                checks.append(Check("Matching: " + report.source_id.replace("_", " "), "Grey", "Optional; not selected", False))
    except (ValueError, OSError):
        checks.append(Check("Matching", "Red", "Missing or invalid matching configuration"))
    try:
        service = ApplicationConfigurationService(root)
        defaults = service.default_options()
        app = service.inspect(options=defaults)
        # Selection of an individual application is not global configuration.
        blockers = [c for c in app.checks if c.blocking and c.component != "application"]
        if blockers or token is None:
            detail = ", ".join(dict.fromkeys(c.component.replace("_", " ") for c in blockers))
            checks.append(Check("Application generation", "Red", "Missing or invalid: " + (detail or "API credentials")))
        else:
            values = service.provider.read_dotenv()
            config = ApplicationGenerationConfigSnapshot(service.provider.setting(values, "APPLICATION_MODEL", DEFAULT_APPLICATION_MODEL),
                                                          defaults.settings, service.provider.connection(values))
            _, catalog = application_catalog(root)
            checks.append(store.check("application", "Application generation", application_identity(config, catalog, app.materials), token=token))
        for check in app.checks:
            if check.status.value in {"disabled", "optional_absent"}:
                checks.append(Check("Applications: " + check.component.replace("_", " "), "Grey", "Optional or not selected", False))
    except (ValueError, OSError):
        checks.append(Check("Application generation", "Red", "Missing or invalid application configuration"))
    checks.append(Check("External LaTeX tools", "Grey", "Optional; verified through document operations", False))
    return checks
