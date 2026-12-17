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
    """Copy a file only when its destination is absent."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    if source.is_file() and not destination.exists():
        shutil.copy2(source, destination)
        print(f"{label}: {destination.relative_to(ROOT)}")
        return True
    return False


def copy_tree_missing(source, destination):
    """Migrate legacy files without replacing user data."""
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
    """Migrate old materials and restore missing profile examples."""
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

    # Restore only missing working files from protected examples.
    profile_files = [
        "Master_CV.tex",
        "Transferable_Skills_Evidence_Bank.txt",
        "Cover_Letter_Template.tex",
    ]
    restored = []
    for relative in profile_files:
        if copy_if_missing(DEFAULT_PROFILE / relative, USER_PROFILE / relative, "Restored"):
            restored.append(relative)

    # Ensure the optional previous-letter folder exists.
    previous.mkdir(parents=True, exist_ok=True)

    # Identify empty profile files without changing them.
    empty_files = [
        name for name in profile_files
        if (USER_PROFILE / name).is_file()
        and (USER_PROFILE / name).stat().st_size == 0
    ]

    # Explain the example profile and its intended use.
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

    # Warn when example files were restored.
    if restored:
        print("\nWARNING: Example profile files were restored:")
        for name in restored:
            print(f"  - {name}")
        print("Replace these John Smith examples before real applications.")

    # Warn about empty files while preserving their contents.
    if empty_files:
        print("\nWARNING: These profile files are empty and were left untouched:")
        for name in empty_files:
            print(f"  - {name}")


def main():
    """Create local runtime folders without overwriting user files."""
    folders = (
        "searches", "filters", "prompts", "Applications",
        "Output", "Debugging", "linkedin_profile",
    )
    for folder in folders:
        (ROOT / folder).mkdir(parents=True, exist_ok=True)

    # Migrate legacy private folders without replacing existing files.
    migrations = (
        ("searches", "searches"),
        ("filters", "filters"),
        ("prompts", "prompts"),
        ("applications", "Applications"),
        ("data/output", "Output"),
        ("data/debugging", "Debugging"),
        ("linkedin_profile", "linkedin_profile"),
    )
    for old, new in migrations:
        copy_tree_missing(LEGACY_PRIVATE / old, ROOT / new)
    copy_if_missing(LEGACY_PRIVATE / ".env", ROOT / ".env", "Migrated")

    # Install only the active scraper configuration examples.
    copy_if_missing(EXAMPLES / "searches/Search_list.py", ROOT / "searches/Search_list.py")
    copy_if_missing(EXAMPLES / "filters/Basic_filters.py", ROOT / "filters/Basic_filters.py")
    for name in (
        "01_Filter_prompt.txt",
        "02_Matching_prompt.txt",
        "Candidate_Profile.txt",
        "Search_Preferences.txt",
    ):
        copy_if_missing(EXAMPLES / "prompts" / name, ROOT / "prompts" / name)

    # Initialise the separate application-generation profile.
    initialise_profile()

    # Create an API-key template only when no local file exists.
    env = ROOT / ".env"
    if not env.exists():
        env.write_text(
            "OPENAI_API_KEY=replace_with_your_api_key\n",
            encoding="utf-8",
        )
        print(f"Created: {env.relative_to(ROOT)}")

    print("\nLocal setup complete.")
    print("Edit My_Profile before generating application documents.")


if __name__ == "__main__":
    main()
