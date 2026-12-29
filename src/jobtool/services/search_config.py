"""Load the existing Python search list without importing project-wide config."""
from __future__ import annotations

from ..runtime_paths import resource_path
import importlib.util
from pathlib import Path
from types import ModuleType

from .scraping import SearchDefinition


class SearchConfigError(ValueError):
    """The configured search list is unavailable or invalid."""


class SearchConfigService:
    def __init__(self, project_root: Path):
        self.project_root = Path(project_root)

    def load(self) -> tuple[SearchDefinition, ...]:
        local = self.project_root / "searches" / "Search_list.py"
        example = resource_path(self.project_root, "examples/searches/Search_list.py")
        selected = local if local.is_file() else example if example.is_file() else None
        if selected is None:
            raise SearchConfigError("No search configuration found (searched searches/Search_list.py and examples/searches/Search_list.py)")
        try:
            module = self._load_module(selected)
            parser = getattr(module, "search_list", None)
            if not callable(parser):
                raise SearchConfigError("Search configuration must define search_list()")
            rows = parser()
            if not isinstance(rows, (tuple, list)) or not rows:
                raise SearchConfigError("Search configuration must return at least one search")
            result = tuple(SearchDefinition.from_legacy_tuple(tuple(row), result_limit=200) for row in rows)
        except SearchConfigError:
            raise
        except Exception as exc:
            raise SearchConfigError(f"Could not load {selected}: {exc}") from exc
        return result

    @staticmethod
    def _load_module(path: Path) -> ModuleType:
        spec = importlib.util.spec_from_file_location("jobtool_user_search_list", path)
        if spec is None or spec.loader is None:
            raise SearchConfigError(f"Could not load search configuration: {path}")
        module = importlib.util.module_from_spec(spec)
        # Read fresh source rather than a potentially stale timestamp-based pyc.
        exec(compile(path.read_bytes(), str(path), "exec"), module.__dict__)
        return module
