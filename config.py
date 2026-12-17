"""Central paths and settings with personal-first configuration."""
from pathlib import Path
import os

PROJECT_DIR = Path(__file__).resolve().parent
EXAMPLES_DIR = PROJECT_DIR / "examples"
MY_PROFILE_DIR = PROJECT_DIR / "My_Profile"

try:
    from dotenv import load_dotenv
    load_dotenv(PROJECT_DIR / ".env")
except ImportError:
    pass

# Keep user settings and generated data local.
INPUT_DIR = PROJECT_DIR / "prompts"
OUTPUT_DIR = PROJECT_DIR / "Output"
DEBUG_DIR = PROJECT_DIR / "Debugging"
HISTORY_DIR = DEBUG_DIR / "history"
APPLICATIONS_DIR = PROJECT_DIR / "Applications"

# Resolve the active personal profile files.
MASTER_CV_FILE = MY_PROFILE_DIR / "Master_CV.tex"
TRANSFERABLE_SKILLS_FILE = MY_PROFILE_DIR / "Transferable_Skills_Evidence_Bank.txt"
COVER_LETTER_TEMPLATE_FILE = MY_PROFILE_DIR / "Cover_Letter_Template.tex"

# Keep the persistent LinkedIn browser session configurable.
LINKEDIN_PROFILE_DIR = Path(
    os.getenv("LINKEDIN_PROFILE_DIR", str(PROJECT_DIR / "linkedin_profile"))
).expanduser()

# Resolve local database and log locations.
ALL_JOBS_DB = OUTPUT_DIR / "all_jobs.db"
JOBS_DB = OUTPUT_DIR / "jobs.db"
LOG_FILE = OUTPUT_DIR / "log.txt"

# Prefer personal prompts, falling back to public examples.
def local_or_example(filename):
    local_path = INPUT_DIR / filename
    example_path = EXAMPLES_DIR / "prompts" / filename
    return local_path if local_path.exists() else example_path


FILTER_PROMPT = local_or_example("01_Filter_prompt.txt")
CANDIDATE_PROFILE_FILE = INPUT_DIR / "Candidate_Profile.txt"
EXAMPLE_CANDIDATE_PROFILE_FILE = EXAMPLES_DIR / "prompts" / "Candidate_Profile.txt"
SEARCH_PREFERENCES_FILE = INPUT_DIR / "Search_Preferences.txt"
EXAMPLE_SEARCH_PREFERENCES_FILE = EXAMPLES_DIR / "prompts" / "Search_Preferences.txt"
MATCHING_PROMPT = local_or_example("02_Matching_prompt.txt")

# Load personal search and filter settings when available.
def load_personal_module(local_path, example_path, module_name):
    import importlib.util
    chosen = local_path if local_path.exists() else example_path
    spec = importlib.util.spec_from_file_location(module_name, chosen)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not load configuration module: {chosen}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SEARCH_LIST_MODULE = load_personal_module(
    PROJECT_DIR / "searches" / "Search_list.py",
    EXAMPLES_DIR / "searches" / "Search_list.py",
    "job_search_list_config",
)
FILTERS_MODULE = load_personal_module(
    PROJECT_DIR / "filters" / "Basic_filters.py",
    EXAMPLES_DIR / "filters" / "Basic_filters.py",
    "job_basic_filters_config",
)

# Redirect the retired model ID in existing local settings.
def configured_model(setting_name):
    model = os.getenv(setting_name, "gpt-6.1-terra")
    if model == "gpt-5-mini":
        return "gpt-6.1-terra"
    return model


FILTER_MODEL = configured_model("FILTER_MODEL")
MATCHING_MODEL = configured_model("MATCHING_MODEL")
APPLICATION_MODEL = configured_model("APPLICATION_MODEL")
