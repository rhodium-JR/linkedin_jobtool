"""Isolated characterization of the legacy scraper's real callbacks."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys


HARNESS = r'''
import ast, datetime, importlib.util, json, logging, os, sqlite3, sys, tempfile, types
from pathlib import Path

root = Path(os.environ["SCRAPER_TEST_ROOT"]).resolve()
master, shortlist = root / "master.sqlite", root / "shortlist.sqlite"
logfile = root / "scraper.log"
opened = []
_sqlite_connect = sqlite3.connect
def real_connect(path, *args, **kwargs):
    connection = _sqlite_connect(path, *args, **kwargs)
    connection.row_factory = sqlite3.Row
    return connection
def safe_connect(path, *args, **kwargs):
    resolved = Path(path).resolve()
    assert resolved.is_relative_to(root), resolved
    opened.append(str(resolved))
    return real_connect(path, *args, **kwargs)
sqlite3.connect = safe_connect

# Obtain the actual legacy column declarations without importing config.py.
tree = ast.parse(Path(os.environ["SCRAPER_REPO"] , "database.py").read_text(encoding="utf-8"))
decls = {}
for node in tree.body:
    if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
        if node.targets[0].id in {"JOB_COLUMNS", "MATCH_COLUMNS"}:
            decls[node.targets[0].id] = ast.literal_eval(node.value)
for path, suffix in ((master, ""), (shortlist, ", " + decls["MATCH_COLUMNS"])):
    db = real_connect(path)
    db.execute(f"CREATE TABLE jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, {decls['JOB_COLUMNS']}{suffix})")
    db.commit(); db.close()

events = types.SimpleNamespace(BEGIN="begin", DATA="data", ERROR="error", END="end")
class EventData:
    def __init__(self, **kw):
        values = dict(link="", title="", company="", place="", date_text="", description="", company_link="", insights=[])
        values.update(kw)
        self.__dict__.update(values)
class EventBegin:
    def __init__(self, job_total=0): self.job_total = job_total
class Query:
    def __init__(self, url): self.url = url
class QueryOptions:
    def __init__(self, limit=25): self.limit = limit
instances = []
atexit_calls = []
class FakeScraper:
    def __init__(self, **kwargs): self.kwargs=kwargs; self.listeners={}; self.runs=[]; self.close_count=0; instances.append(self)
    def on(self, event, callback, **kwargs): self.listeners.setdefault(event, []).append(callback)
    def run(self, query, options=None):
        self.runs.append((query.url, options.limit))
        behavior = os.environ.get("SCRAPER_RUN_BEHAVIOR", "normal")
        if behavior == "empty-first" and len(self.runs) == 1: raise module.EmptyPaginationPage()
        if behavior == "error-first" and len(self.runs) == 1: raise RuntimeError("synthetic search failure")
        if behavior == "emit":
            self.listeners[events.BEGIN][0](EventBegin(4))
            self.listeners[events.ERROR][0]("synthetic scraper event")
    def close(self): self.close_count += 1

fake_custom = types.ModuleType("custom_linkedin_scraper")
fake_custom.LinkedinScraper=FakeScraper; fake_custom.Events=events; fake_custom.EventData=EventData; fake_custom.EventBegin=EventBegin; fake_custom.Query=Query; fake_custom.QueryOptions=QueryOptions
sys.modules["custom_linkedin_scraper"] = fake_custom

searches = [("Alpha", "DE", "https://example.test/a"), ("Beta", "NL", "https://example.test/b")]
config = types.ModuleType("config"); config.ALL_JOBS_DB=master; config.LOG_FILE=logfile; config.LINKEDIN_PROFILE_DIR=root/"profile"
config.SEARCH_LIST_MODULE=types.SimpleNamespace(search_list=lambda: list(searches))

dbmod = types.ModuleType("database")
def initialize():
    for path in (master, shortlist):
        assert Path(path).resolve().is_relative_to(root)
dbmod.initialise_databases=initialize
sync=[]
def remove(identifier):
    sync.append(("remove",identifier))
    with real_connect(shortlist) as c: c.execute("DELETE FROM jobs WHERE linkedin_id=?",(identifier,))
def update_seen(identifier, stamp, url):
    sync.append(("seen",identifier,stamp,url))
    with real_connect(shortlist) as c: c.execute("UPDATE jobs SET last_seen=?,search_url=COALESCE(?,search_url) WHERE linkedin_id=?",(stamp,url,identifier))
dbmod.remove_accepted_job=remove; dbmod.update_accepted_job_seen=update_seen; dbmod.initialise_databases=initialize

class Tracker:
    def __init__(self,*args): self.args=args; self.updates=[]; self.finished=0
    def update(self,*args): self.updates.append(args)
    def finish(self): self.finished+=1
tracker_instances=[]
def tracker(*args):
    obj=Tracker(*args); tracker_instances.append(obj); return obj
samples=[]
progress=types.ModuleType("progress_tracker"); progress.ProgressTracker=tracker; progress.save_sample=lambda *a:samples.append(a); progress.format_duration=lambda seconds:f"{int(seconds)}s"
lang=types.ModuleType("langdetect"); lang.LangDetectException=type("LangDetectException",(Exception,),{}); lang.detect=lambda text: os.environ.get("SCRAPER_LANGUAGE","en"); sys.modules["langdetect"]=lang
import atexit; atexit.register=lambda fn: atexit_calls.append(fn)

source=Path(os.environ["SCRAPER_REPO"],"scraper.py")
spec=importlib.util.spec_from_file_location("scraper_under_test",source); module=importlib.util.module_from_spec(spec); sys.modules[spec.name]=module
spec.loader.exec_module(module)
assert not instances, "importing scraper.py must not construct a browser"
assert not atexit_calls, "importing scraper.py must not register shutdown handlers"
assert not opened, "importing scraper.py must not access the legacy databases"
assert not logfile.exists(), "importing scraper.py must not write a log file"
assert "config" not in sys.modules and "database" not in sys.modules and "progress_tracker" not in sys.modules
sys.modules.update(config=config, database=dbmod, progress_tracker=progress)
module.main()

# Callback checks against the actual loaded functions and temporary DBs.
state = module.ScrapeRunState([("Alpha", "DE", "https://example.test/search")], str(master), str(logfile))
state.current_country="DE"; state.current_search_url="https://example.test/search"; state.current_search_name="Alpha"
state.stats["countries"]={"DE":{"found":0,"valid":0}}
module.on_begin(state, EventBegin(3))
def seed_shortlist(identifier, seen="old"):
    with real_connect(shortlist) as c:
        c.execute("INSERT INTO jobs(linkedin_id,title,last_seen) VALUES(?,?,?)",(identifier,"Synthetic",seen))
def row(identifier):
    with real_connect(master) as c:
        return c.execute("SELECT * FROM jobs WHERE linkedin_id IS ? ORDER BY id DESC LIMIT 1",(identifier,)).fetchone()
def callback(link, description, title="Engineer", insights=None):
    module.on_data(state, EventData(link=link,title=title,company="Example Co",place=123,date_text="2 days ago",description=description,company_link="https://example.test/company",insights=insights or ["Hybrid"]))

english_description = "Synthetic English description used in characterization; this paragraph is deliberately longer than eighty weighted characters."
callback("https://www.linkedin.com/jobs/view/101/",english_description)
new=row("101"); assert new["country"]=="DE" and new["location"]=="123" and new["title"]=="Engineer" and new["company_link"]=="https://example.test/company" and json.loads(new["insights"])==["Hybrid"]
assert new["first_seen"]==new["last_seen"] and new["language"]=="en" and new["LangDet"]=="Y" and new["prompted"]=="N"
seed_shortlist("101")
old_seen=new["last_seen"]
callback("https://www.linkedin.com/jobs/view/101/",english_description,title="Engineer II")
same=row("101"); assert same["first_seen"]==old_seen and same["title"]=="Engineer II" and sync[-1][0]=="seen" and sync[-1][1]=="101"

with real_connect(master) as c:
    c.execute("UPDATE jobs SET rejected='Y',rejection_point='p',rejection_reason='r',prompted='Y',processing_status='DONE',ai_summary='old',last_processed='then',processing_error='bad' WHERE linkedin_id='101'")
callback("https://www.linkedin.com/jobs/view/101/","A changed synthetic English description.")
changed=row("101"); assert changed["description"].startswith("A changed") and changed["rejected"]=="N" and changed["rejection_point"] is None and changed["rejection_reason"] is None and changed["prompted"]=="N" and changed["processing_status"]=="SCRAPED" and changed["ai_summary"] is None and changed["last_processed"] is None and changed["processing_error"] is None
with real_connect(shortlist) as c: assert c.execute("SELECT COUNT(*) FROM jobs WHERE linkedin_id='101'").fetchone()[0]==0
assert sync[-1]==("remove","101")

with real_connect(master) as c: c.execute("UPDATE jobs SET description='Keep this description',description_hash='keep-hash' WHERE linkedin_id='101'")
callback("https://www.linkedin.com/jobs/view/101/","")
empty=row("101"); assert empty["description"]=="Keep this description" and empty["description_hash"]=="keep-hash"

callback("https://linkedin.example/unparseable","Synthetic description")
callback("https://linkedin.example/unparseable","Synthetic description")
with real_connect(master) as c: assert c.execute("SELECT COUNT(*) FROM jobs WHERE linkedin_id IS NULL").fetchone()[0]==2

before=len(opened); os.environ["SCRAPER_LANGUAGE"]="de"; callback("https://www.linkedin.com/jobs/view/202/","Nicht englischer Beispieltext mit deutlich mehr als achtzig gewichteten Zeichen fuer diesen synthetischen Testfall.")
assert len(opened)==before
os.environ["SCRAPER_LANGUAGE"]="unknown"; callback("https://www.linkedin.com/jobs/view/203/","Unclassified synthetic content")
assert row("203")["LangDet"]=="N"

print(json.dumps({"opened":opened,"runs":[list(x) for x in instances[0].runs],"close_count":instances[0].close_count,"atexit_count":len(atexit_calls),"sync":sync,"stats":state.stats,"search_jobs":state.current_search_jobs,"sample_count":len(samples),"log_exists":logfile.exists()}))
'''


def test_legacy_scraper_characterization_is_isolated(tmp_path):
    repo = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    env["SCRAPER_TEST_ROOT"] = str(tmp_path)
    env["SCRAPER_REPO"] = str(repo)
    env["PYTHONIOENCODING"] = "utf-8"
    result = subprocess.run(
        [str(repo / ".venv" / "Scripts" / "python.exe"), "-c", HARNESS],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    outcome = json.loads(result.stdout.splitlines()[-1])
    assert outcome["runs"] == [["https://example.test/a", 200], ["https://example.test/b", 200]]
    assert outcome["close_count"] == 1
    assert outcome["atexit_count"] == 1
    assert outcome["sample_count"] == 1  # total run duration; no BEGIN event in normal fake runs
    assert outcome["stats"]["jobs_found"] == 8
    assert outcome["stats"]["duplicates"] == 3
    assert outcome["stats"]["english"] == 2
    assert outcome["stats"]["undetected"] == 5
    assert outcome["stats"]["countries"]["DE"] == {"found": 8, "valid": 2}
    assert outcome["search_jobs"] == 8
    assert all(Path(path).is_relative_to(tmp_path) for path in outcome["opened"])
