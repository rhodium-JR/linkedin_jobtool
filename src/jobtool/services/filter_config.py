"""Validated snapshots of the existing personal/example deterministic rules."""
from __future__ import annotations

from ..runtime_paths import resource_path
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path

from .filter_rules import FilterRule, normalise_filter_text


class FilterConfigError(ValueError):
    """The active filter configuration is missing or invalid."""


RULE_EVALUATION_VERSION = 1
_CATEGORIES = ("title", "description", "location", "company")


@dataclass(frozen=True)
class FilterRuleSet:
    title: tuple[FilterRule, ...] = ()
    description: tuple[FilterRule, ...] = ()
    location: tuple[FilterRule, ...] = ()
    company: tuple[FilterRule, ...] = ()

    def __post_init__(self) -> None:
        for category in _CATEGORIES:
            rules = getattr(self, category)
            if not isinstance(rules, (list, tuple)):
                raise FilterConfigError(f"{category} filters must be a list or tuple")
            validated = []
            for index, rule in enumerate(rules, start=1):
                if (not isinstance(rule, (list, tuple)) or len(rule) != 2
                        or any(not isinstance(value, str) or not value.strip() for value in rule)
                        or not normalise_filter_text(rule[0])):
                    raise FilterConfigError(f"Invalid {category} filter at position {index}; expected a phrase and reason")
                validated.append(tuple(rule))
            object.__setattr__(self, category, tuple(validated))

    @property
    def fingerprint(self) -> str:
        """SHA-256 of UTF-8 compact JSON, ordered categories and ordered rules."""
        serialized = json.dumps(
            {"evaluation_version": RULE_EVALUATION_VERSION,
             "rules": [[category, getattr(self, category)] for category in _CATEGORIES]},
            ensure_ascii=False, separators=(",", ":"),
        )
        return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


class FilterConfigService:
    """Load get_filters() from the existing trusted local Python configuration."""

    def __init__(self, project_root: Path):
        self.project_root = Path(project_root)

    def load(self) -> FilterRuleSet:
        local = self.project_root / "filters" / "Basic_filters.py"
        example = resource_path(self.project_root, "examples/filters/Basic_filters.py")
        try:
            local.lstat()
        except FileNotFoundError:
            selected = example
        except OSError as exc:
            raise FilterConfigError(f"Cannot inspect filters/Basic_filters.py ({type(exc).__name__})") from None
        else:
            selected = local
        label = "filters/Basic_filters.py" if selected == local else "examples/filters/Basic_filters.py"
        try:
            source = selected.read_bytes()
        except FileNotFoundError:
            if selected == example:
                raise FilterConfigError("Missing filter configuration (searched filters/Basic_filters.py and examples/filters/Basic_filters.py)") from None
            raise FilterConfigError("Active filters/Basic_filters.py is unavailable") from None
        except OSError as exc:
            raise FilterConfigError(f"Could not read {label} ({type(exc).__name__})") from None
        try:
            # Execute fresh source, avoiding timestamp-based bytecode caching
            # when the user edits a rule between runs.
            namespace = {"__file__": str(selected), "__name__": "jobtool_filter_config"}
            exec(compile(source, str(selected), "exec"), namespace)
            get_filters = namespace.get("get_filters")
            if callable(get_filters):
                rules = get_filters()
            else:
                rules = None
        except (Exception, SystemExit) as exc:
            raise FilterConfigError(f"Could not load {label} ({type(exc).__name__})") from None
        try:
            if not callable(get_filters):
                raise FilterConfigError("Configuration must define get_filters()")
            if not isinstance(rules, (list, tuple)) or len(rules) != 4:
                raise FilterConfigError("get_filters() must return four rule lists in title, description, location, company order")
            result = FilterRuleSet(*rules)
            # Verify the snapshot can be serialized before the run starts.
            result.fingerprint
            return result
        except FilterConfigError as exc:
            raise FilterConfigError(f"Invalid {label}: {exc}") from None
        except UnicodeError:
            raise FilterConfigError(f"Invalid {label}: rule text must be valid UTF-8") from None
