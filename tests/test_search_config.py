from pathlib import Path

import pytest

from jobtool.services.search_config import SearchConfigError, SearchConfigService


def write(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


def test_search_config_uses_existing_tuple_format_and_local_precedence(tmp_path):
    write(tmp_path / "examples/searches/Search_list.py", "def search_list(): return [('Example','US','https://linkedin.com/jobs/search/?x=1')]\n")
    write(tmp_path / "searches/Search_list.py", "def search_list(): return [('Local','DE','https://www.linkedin.com/jobs/search/')]\n")
    search, = SearchConfigService(tmp_path).load()
    assert (search.name, search.country, search.url, search.result_limit) == (
        "Local", "DE", "https://www.linkedin.com/jobs/search/", 200)


def test_search_config_falls_back_to_example(tmp_path):
    write(tmp_path / "examples/searches/Search_list.py", "def search_list(): return [('Example','US','https://linkedin.com/jobs/search/')]\n")
    search, = SearchConfigService(tmp_path).load()
    assert search.name == "Example"


@pytest.mark.parametrize("body", [
    "def search_list(): return []\n",
    "def search_list(): return [('Bad','US','not a URL')]\n",
    "def search_list(): raise RuntimeError('broken config')\n",
    "searches = []\n",
])
def test_invalid_config_is_reported(tmp_path, body):
    write(tmp_path / "examples/searches/Search_list.py", body)
    with pytest.raises(SearchConfigError):
        SearchConfigService(tmp_path).load()


def test_missing_config_is_reported(tmp_path):
    with pytest.raises(SearchConfigError, match="No search configuration"):
        SearchConfigService(tmp_path).load()
