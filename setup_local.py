"""Create local folders and safely initialise the user profile."""
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parent
EXAMPLES = ROOT / "examples"
DEFAULT_PROFILE = ROOT / "defaults" / "example_profile"
USER_PROFILE = ROOT / "My_Profile"
LEGACY_PRIVATE = ROOT / "private"
LEGACY_MATERIALS = ROOT / "application_materials"


def copy_if_missing(source, destination, label="Created"):
    """Copy one file only when the destination does not exist."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    if source.is_file() and not destination.exists():
        shutil.copy2(source, destination)
        print(f"{label}: {destination.relative_to(ROOT)}")
        return True
    return False


def copy_tree_missing(source, destination):
    """Migrate files without replacing any existing destination."""
    if not source.exists():
        return
    for item in source.rglob("*"):
        relative = item.relative_to(source)
        target = destination / relative
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        elif not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)
            print(f"Migrated: {target.relative_to(ROOT)}")


def initialise_profile():
    """Migrate old resources, then restore missing starter files."""
    USER_PROFILE.mkdir(parents=True, exist_ok=True)
    previous = USER_PROFILE / "Previous_Cover_Letters"

    # Preserve older personal materials before installing examples.
    legacy_map = {
        "Master_CV.tex": USER_PROFILE / "Master_CV.tex",
        "Cover_Letter_Template.tex": USER_PROFILE / "Cover_Letter_Template.tex",
        "Cover_Letter_Examples.txt": previous / "Previous_Cover_Letters.txt",
    }
    for old_name, destination in legacy_map.items():
        copy_if_missing(LEGACY_MATERIALS / old_name, destination, "Migrated")

    # Preserve older private-folder material where possible.
    copy_tree_missing(LEGACY_PRIVATE / "application_materials", USER_PROFILE)

    # Create the personal working copies from protected defaults.
    profile_files = [
        "Master_CV.tex",
        "Transferable_Skills_Evidence_Bank.txt",
        "Cover_Letter_Template.tex",
    ]
    restored = []
    for relative in profile_files:
        destination = USER_PROFILE / relative
        source = DEFAULT_PROFILE / relative
        if copy_if_missing(source, destination, "Restored"):
            restored.append(relative)

    # Recreate the optional previous-letter folder when missing.
    previous.mkdir(parents=True, exist_ok=True)

    # Warn about empty files without overwriting user content.
    empty_files = [
        relative for relative in profile_files
        if (USER_PROFILE / relative).is_file()
        and (USER_PROFILE / relative).stat().st_size == 0
    ]

    # Explain that starter examples must be replaced before real applications.
    readme = USER_PROFILE / "README.txt"
    if not readme.exists():
        readme.write_text(
            "YOUR PERSONAL APPLICATION PROFILE\n\n"
            "Replace the John Smith example files with your own information. "
            "John Smith is fictional; these files are examples only.\n\n"
            "Master_CV.tex: your factual master CV in LaTeX.\n"
            "Transferable_Skills_Evidence_Bank.txt: your skills and evidence.\n"
            "Cover_Letter_Template.tex: your LaTeX letter layout.\n"
            "Previous_Cover_Letters/: optional examples of your own letters.\n\n"
            "Previous cover letters are optional. The tool must not treat "
            "the fictional example profile as your real experience.\n",
            encoding="utf-8",
        )
        print(f"Created: {readme.relative_to(ROOT)}")

    if restored:
        print("\\nWARNING: Example profile files were restored:")
        for relative in restored:
            print(f"  - {relative}")
        print("Replace these John Smith examples before generating applications.")
    if empty_files:
        print("\\nWARNING: These profile files are empty and were left untouched:")
        for relative in empty_files:
            print(f"  - {relative}")


def main():
    """Create the local runtime structure without overwriting user data."""
    folders = [
        "searches", "filters", "prompts", "Applications",
        "Output", "Debugging", "linkedin_profile",
    ]
    for folder in folders:
        (ROOT / folder).mkdir(parents=True, exist_ok=True)

    # Migrate legacy private folders without overwriting files.
    migrations = [
        ("searches", "searches"),
        ("filters", "filters"),
        ("prompts", "prompts"),
        ("applications", "Applications"),
        ("data/output", "Output"),
        ("data/debugging", "Debugging"),
        ("linkedin_profile", "linkedin_profile"),
    ]
    for old, new in migrations:
        copy_tree_missing(LEGACY_PRIVATE / old, ROOT / new)
    copy_if_missing(LEGACY_PRIVATE / ".env", ROOT / ".env", "Migrated")

    # Install public search, filter and prompt starter files.
    copy_if_missing(EXAMPLES / "searches/Search_list.py", ROOT / "searches/Search_list.py")
    copy_if_missing(EXAMPLES / "filters/Basic_filters.py", ROOT / "filters/Basic_filters.py")
    prompt_names = [
        "01_Filter_prompt.txt", "02_Matching_prompt.txt",
        "03_Master_CV_prompt.txt", "04_Tailor_CV_prompt.txt",
        "05_Cover_Letter_prompt.txt", "Candidate_Profile.txt",
        "Search_Preferences.txt",
    ]
    for name in prompt_names:
        copy_if_missing(EXAMPLES / "prompts" / name, ROOT / "prompts" / name)

    # Initialise the new personal profile.
    initialise_profile()

    # Create a local API-key template when absent.
    env = ROOT / ".env"
    if not env.exists():
        env.write_text(
            "OPENAI_API_KEY=replace_with_your_api_key\n"
            "APPLICANT_SURNAME=Example\n",
            encoding="utf-8",
        )
        print(f"Created: {env.relative_to(ROOT)}")

    print("\nLocal setup complete.")
    print("Edit My_Profile before generating application documents.")


if __name__ == "__main__":
    main()
