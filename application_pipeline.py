"""Run the staged CV and cover-letter application workflow."""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, simpledialog

from openai import OpenAI

from config import APPLICATION_MODEL, MY_PROFILE_DIR, APPLICATIONS_DIR

ROOT = Path(__file__).resolve().parent
PROMPTS = ROOT / "examples" / "application_pipeline"


def read_text(path: Path, required: bool = True) -> str:
    if not path.is_file():
        if required:
            raise FileNotFoundError(f"Required file not found: {path}")
        return ""
    return path.read_text(encoding="utf-8-sig").strip()


def ask_file(title: str, patterns: tuple[str, ...] = ("*.txt",)) -> Path:
    root = tk.Tk()
    root.withdraw()
    try:
        chosen = filedialog.askopenfilename(
            title=title,
            filetypes=[("Supported files", " ".join(patterns)), ("All files", "*.*")],
        )
    finally:
        root.destroy()
    if not chosen:
        raise RuntimeError(f"No file selected: {title}")
    return Path(chosen)


def ask_folder(initial: Path) -> Path:
    root = tk.Tk()
    root.withdraw()
    try:
        chosen = filedialog.askdirectory(title="Choose application output folder", initialdir=str(initial))
    finally:
        root.destroy()
    if not chosen:
        raise RuntimeError("No output folder selected.")
    folder = Path(chosen)
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def ask_comments() -> str:
    root = tk.Tk()
    root.withdraw()
    try:
        value = simpledialog.askstring(
            "Application instructions",
            "Optional corrections or instructions for this application:",
            parent=root,
        )
    finally:
        root.destroy()
    return (value or "").strip()


def prompt(name: str) -> str:
    return read_text(PROMPTS / name)


def request(client: OpenAI, instruction: str, label: str) -> str:
    print(f"\nRunning {label} ({len(instruction):,} prompt characters)...", flush=True)
    result = client.responses.create(model=APPLICATION_MODEL, input=instruction)
    text = (result.output_text or "").strip()
    if not text:
        raise RuntimeError(f"The model returned an empty response for {label}.")
    return text


def json_result(raw: str, label: str) -> dict:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.I)
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start < 0 or end < start:
        raise ValueError(f"{label} did not return a JSON object.")
    try:
        return json.loads(cleaned[start:end + 1])
    except json.JSONDecodeError as exc:
        raise ValueError(f"{label} returned invalid JSON: {exc}") from exc


def save(folder: Path, filename: str, content: str) -> Path:
    target = folder / filename
    target.write_text(content.strip() + "\n", encoding="utf-8")
    print(f"Saved: {target}", flush=True)
    return target


def latex_result(raw: str, label: str) -> str:
    text = re.sub(r"^```(?:latex|tex)?\s*|\s*```$", "", raw.strip(), flags=re.I)
    if r"\documentclass" not in text or r"\begin{document}" not in text or r"\end{document}" not in text:
        raise ValueError(f"{label} is not a complete LaTeX document; it was not saved.")
    return text


def build_application(client: OpenAI, quick: bool = False) -> Path:
    previous_letters = []
    letters_dir = MY_PROFILE_DIR / "Previous_Cover_Letters"
    if letters_dir.is_dir():
        for letter_path in sorted(letters_dir.glob("*.txt")):
            previous_letters.append(f"LETTER CL_{len(previous_letters) + 1:03d} ({letter_path.name}):\n" + read_text(letter_path))
    profile = {
        "cv": read_text(MY_PROFILE_DIR / "Master_CV.tex"),
        "skills": read_text(MY_PROFILE_DIR / "Transferable_Skills_Evidence_Bank.txt"),
        "template": read_text(MY_PROFILE_DIR / "Cover_Letter_Template.tex"),
        "letters": "\n\n".join(previous_letters),
        "feedback": read_text(MY_PROFILE_DIR / "Feedback_Notes.txt", required=False),
    }
    job_path = ask_file("Select the complete job description", ("*.txt", "*.md"))
    job = read_text(job_path)
    output = ask_folder(APPLICATIONS_DIR)
    comments = ask_comments()
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    folder = output / f"Application_{stamp}"
    folder.mkdir(parents=True, exist_ok=True)
    save(folder, "Job_Description.txt", job)

    # P01 analyses the vacancy; employer research is not fabricated.
    p01 = request(client, prompt("P01.txt") + "\n\nJOB DESCRIPTION:\n" + job +
                  "\n\nEMPLOYER RESEARCH LIMITATION: Do not claim to browse or research live websites. Use only supplied employer facts; otherwise state research unavailable.", "P01 job analysis")
    p01_data = json_result(p01, "P01")
    save(folder, "P01_Job_Analysis.json", json.dumps(p01_data, ensure_ascii=False, indent=2))

    # P02 builds a traceable candidate evidence base.
    p02_input = ("MASTER CV (CV_001):\n" + profile["cv"] +
                 "\n\nTRANSFERABLE SKILLS (SKILLS_001):\n" + profile["skills"] +
                 "\n\nPREVIOUS COVER LETTERS (CL archive):\n" + (profile["letters"] or "No previous letters supplied."))
    p02 = request(client, prompt("P02.txt") + "\n\n" + p02_input, "P02 candidate evidence")
    p02_data = json_result(p02, "P02")
    save(folder, "P02_Candidate_Knowledge_Base.json", json.dumps(p02_data, ensure_ascii=False, indent=2))

    # Full mode analyses writing style and historical feedback.
    if not quick and profile["letters"]:
        p05 = request(client, prompt("P05.txt") + "\n\nHISTORICAL COVER LETTERS:\n" + profile["letters"], "P05 writing style")
        p05_data = json_result(p05, "P05")
    else:
        p05_data = {"metadata": {"profile_version": "1.0", "letters_analysed": [], "number_of_letters_analysed": 0},
                    "writing_profile": {"overall_style": {"tone": "Natural, straightforward professional English; use candidate-provided instructions as guidance."}, "patterns_to_preserve": []}}
    if not quick:
        save(folder, "P05_Writing_Style_Profile.json", json.dumps(p05_data, ensure_ascii=False, indent=2))

    # Full mode analyses recurring candidate feedback.
    if not quick:
        p06_input = profile["feedback"] or "No candidate feedback notes supplied."
        p06 = request(client, prompt("P06_Feedback_Profile_Analyst.txt") + "\n\nCANDIDATE FEEDBACK:\n" + p06_input, "P06 feedback profile")
        p06_data = json_result(p06, "P06")
        save(folder, "P06_Feedback_Profile.json", json.dumps(p06_data, ensure_ascii=False, indent=2))
    else:
        p06_data = {"metadata": {"profile_version": "quick-mode", "feedback_analysed": False}, "preferences": [], "explicit_constraints": []}
    # P03 combines role, evidence and style into an application strategy.
    p03_input = ("JOB DESCRIPTION AND EMPLOYER ANALYSIS:\n" + json.dumps(p01_data, ensure_ascii=False) +
                 "\n\nCANDIDATE KNOWLEDGE BASE:\n" + json.dumps(p02_data, ensure_ascii=False) +
                 "\n\nWRITING STYLE PROFILE:\n" + json.dumps(p05_data, ensure_ascii=False) +
                 "\n\nFEEDBACK PROFILE:\n" + json.dumps(p06_data, ensure_ascii=False) +
                 "\n\nCURRENT INSTRUCTIONS:\n" + (comments or "None supplied."))
    p03 = request(client, prompt("P03.txt") + "\n\n" + p03_input, "P03 application strategy")
    p03_data = json_result(p03, "P03")
    save(folder, "P03_Application_Strategy.json", json.dumps(p03_data, ensure_ascii=False, indent=2))

    # P04 edits only the original master CV.
    p04_input = ("ORIGINAL_CV_LATEX:\n" + profile["cv"] +
                 "\n\nCANDIDATE_KNOWLEDGE_BASE:\n" + json.dumps(p02_data, ensure_ascii=False) +
                 "\n\nJOB_DESCRIPTION_ANALYSIS:\n" + json.dumps(p01_data, ensure_ascii=False) +
                 "\n\nAPPLICATION_STRATEGY:\n" + json.dumps(p03_data, ensure_ascii=False) +
                 "\n\nOPTIONAL_CURRENT_INSTRUCTIONS:\n" + (comments or "None supplied."))
    p04 = request(client, prompt("P04.txt") + "\n\n" + p04_input, "P04 conservative CV tailoring")
    cv = latex_result(p04, "P04 tailored CV")
    save(folder, "Tailored_CV.tex", cv)

    # P07 drafts the cover letter from the tailored CV and evidence.
    p07_input = ("JOB_DESCRIPTION:\n" + job +
                 "\n\nJOB_DESCRIPTION_AND_EMPLOYER_ANALYSIS:\n" + json.dumps(p01_data, ensure_ascii=False) +
                 "\n\nCANDIDATE_KNOWLEDGE_BASE:\n" + json.dumps(p02_data, ensure_ascii=False) +
                 "\n\nAPPLICATION_STRATEGY:\n" + json.dumps(p03_data, ensure_ascii=False) +
                 "\n\nCANDIDATE_WRITING_STYLE_PROFILE:\n" + json.dumps(p05_data, ensure_ascii=False) +
                 "\n\nFEEDBACK_PROFILE:\n" + json.dumps(p06_data, ensure_ascii=False) +
                 "\n\nORIGINAL_COVER_LETTER_TEMPLATE_LATEX:\n" + profile["template"] +
                 "\n\nTAILORED_CV (consistency reference):\n" + cv +
                 "\n\nOPTIONAL_CURRENT_INSTRUCTIONS:\n" + (comments or "None supplied."))
    p07 = request(client, prompt("P07.txt") + "\n\n" + p07_input, "P07 initial cover letter")
    initial_letter = latex_result(p07, "P07 initial cover letter")
    save(folder, "Initial_Cover_Letter.tex", initial_letter)

    if not quick:
        # P08 independently identifies weaknesses without rewriting.
        p08_input = ("JOB_DESCRIPTION:\n" + job +
                     "\n\nJOB_DESCRIPTION_AND_EMPLOYER_ANALYSIS:\n" + json.dumps(p01_data, ensure_ascii=False) +
                     "\n\nCANDIDATE_KNOWLEDGE_BASE:\n" + json.dumps(p02_data, ensure_ascii=False) +
                     "\n\nAPPLICATION_STRATEGY:\n" + json.dumps(p03_data, ensure_ascii=False) +
                     "\n\nCANDIDATE_WRITING_STYLE_PROFILE:\n" + json.dumps(p05_data, ensure_ascii=False) +
                     "\n\nCANDIDATE_FEEDBACK_PROFILE:\n" + json.dumps(p06_data, ensure_ascii=False) +
                     "\n\nORIGINAL_CV_LATEX:\n" + profile["cv"] +
                     "\n\nTAILORED_CV_LATEX:\n" + cv +
                     "\n\nDRAFT_COVER_LETTER_LATEX:\n" + initial_letter +
                     "\n\nORIGINAL_COVER_LETTER_TEMPLATE_LATEX:\n" + profile["template"])
        p08 = request(client, prompt("P08_Independent_Application_Critic.txt") + "\n\n" + p08_input, "P08 independent CV and cover-letter critique")
        p08_data = json_result(p08, "P08")
        save(folder, "Application_Critique.json", json.dumps(p08_data, ensure_ascii=False, indent=2))

        # P09 implements critique and current feedback into a review draft.
        p09_input = ("ORIGINAL_COVER_LETTER_TEMPLATE_LATEX:\n" + profile["template"] +
                     "\n\nINITIAL_COVER_LETTER_LATEX:\n" + initial_letter +
                     "\n\nINDEPENDENT_CRITIQUE:\n" + json.dumps(p08_data, ensure_ascii=False) +
                     "\n\nCANDIDATE_KNOWLEDGE_BASE:\n" + json.dumps(p02_data, ensure_ascii=False) +
                     "\n\nAPPLICATION_STRATEGY:\n" + json.dumps(p03_data, ensure_ascii=False) +
                     "\n\nCANDIDATE_WRITING_STYLE_PROFILE:\n" + json.dumps(p05_data, ensure_ascii=False) +
                     "\n\nCANDIDATE_FEEDBACK_PROFILE:\n" + json.dumps(p06_data, ensure_ascii=False) +
                     "\n\nCURRENT_CANDIDATE_COMMENTS:\n" + (comments or "None supplied."))
        p09 = request(client, prompt("P09_Cover_Letter_Revision.txt") + "\n\n" + p09_input, "P09 cover-letter revision")
        revised_letter = latex_result(p09, "P09 revised cover letter")
        save(folder, "Cover_Letter_For_Your_Review.tex", revised_letter)

    else:
        # Quick mode leaves the generated cover letter ready for review.
        save(folder, "Cover_Letter_For_Your_Review.tex", initial_letter)
    print("\n" + ("Quick" if quick else "Full") + " application generation complete.")
    print("Review Tailored_CV.tex and Cover_Letter_For_Your_Review.tex.")
    print("You can run --finalise separately whenever your annotated letter is ready.")
    return folder


def finalise_letter(client) -> None:
    annotated_path = ask_file("Select your annotated cover-letter LaTeX", ("*.tex", "*.txt"))
    annotated = read_text(annotated_path)
    template_path = MY_PROFILE_DIR / "Cover_Letter_Template.tex"
    template = read_text(template_path)
    comments = ask_comments()
    final_prompt = (prompt("P10_Apply_Candidate_LaTeX_Comments.txt") +
                    "\n\nANNOTATED_COVER_LETTER_LATEX:\n" + annotated +
                    "\n\nORIGINAL_TEMPLATE_LATEX:\n" + template +
                    "\n\nOPTIONAL_CANDIDATE_INSTRUCTIONS:\n" + (comments or "None supplied."))
    final = latex_result(request(client, final_prompt, "P10 final cover letter"), "P10 final cover letter")
    save(annotated_path.parent, "Final_Cover_Letter.tex", final)


def main() -> int:
    parser = argparse.ArgumentParser(description="Staged CV and cover-letter generator")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--quick", action="store_true", help="Generate CV and cover letter without the review stages")
    mode.add_argument("--finalise", action="store_true", help="Apply comments to an annotated cover letter")
    args = parser.parse_args()
    client = OpenAI(timeout=900)
    if args.finalise:
        finalise_letter(client)
    else:
        build_application(client, quick=args.quick)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
