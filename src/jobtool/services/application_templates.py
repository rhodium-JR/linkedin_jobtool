"""Conservative structural LaTeX checks; no compilation or source-file changes."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re

from .application_materials import ApplicationPreparationError, MaterialSource
from .candidate_evidence import text_fingerprint


REVISION_MACRO = r"\newcommand{\AI}[1]{\textcolor{red}{#1}}"
TRANSFORMATION_VERSION = 1
_CLASS = re.compile(r"\\documentclass\s*(?:\[[^\]]*\]\s*)?\{([^{}]+)\}")
_BEGIN = re.compile(r"\\begin\s*\{document\}")
_END = re.compile(r"\\end\s*\{document\}")
_PACKAGE = re.compile(r"\\usepackage\s*(?:\[[^\]]*\]\s*)?\{([^{}]+)\}")
_MACRO = re.compile(
    r"\\(?:newcommand|renewcommand|providecommand|DeclareRobustCommand)\*?\s*(?:\{\s*\\AI\s*\}|\\AI\b)"
    r"|\\(?:[egx]?def|let)\s*\\AI\b|\\(?:New|Renew|Provide|Declare)DocumentCommand\s*\{\s*\\AI\s*\}"
)
_COMPATIBLE = re.compile(
    r"\\(?:newcommand|renewcommand|providecommand|DeclareRobustCommand)\*?\s*"
    r"(?:\{\s*\\AI\s*\}|\\AI\b)\s*\[1\]\s*\{\s*\\textcolor\s*\{\s*red\s*\}\s*\{\s*#1\s*\}\s*\}"
)
_ASSET = re.compile(r"\\(?:includegraphics|input|include)\s*(?:\[[^\]]*\]\s*)?\{([^{}]+)\}")
_ENVIRONMENT = re.compile(r"\\(begin|end)\s*\{([A-Za-z*]+)\}")
_CUSTOM_COMMAND = re.compile(
    r"\\(?:newcommand|renewcommand|providecommand|DeclareRobustCommand)\*?\s*(?:\{\s*)?\\([A-Za-z]+)"
    r"|\\(?:[egx]?def|let)\s*\\([A-Za-z]+)"
)
# The established article template has these literal bracket fields. Alternative
# generic labels are supported deliberately; arbitrary bracket text is not a slot.
_ARTICLE_SLOTS = (
    ("recipient", re.compile(r"\[(?:Company and/or Team and Address|Recipient|Company|Employer address)\]", re.I)),
    ("job", re.compile(r"\[(?:job|job title|position|role)\]", re.I)),
    ("body", re.compile(r"\[(?:Text goes here|Body|Letter body|Cover letter body)\]", re.I)),
)


class TemplateError(ApplicationPreparationError):
    pass


def without_comments(text: str) -> str:
    """Blank comments without changing offsets (escaped percent is literal)."""
    result = []
    for line in text.splitlines(keepends=True):
        slash_count = 0
        for index, char in enumerate(line):
            if char == "%" and slash_count % 2 == 0:
                line = line[:index] + "".join("\n" if c == "\n" else " " for c in line[index:])
                break
            slash_count = slash_count + 1 if char == "\\" else 0
        result.append(line)
    return "".join(result)


@dataclass(frozen=True)
class ApplicationTemplateSnapshot:
    source: MaterialSource = field(repr=False)
    document_class: str
    packages: tuple[str, ...]
    slots: tuple[str, ...]
    prepared_text: str = field(repr=False)
    transformations: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    custom_commands: tuple[str, ...] = ()
    prepared_hash: str = field(init=False)

    def __post_init__(self):
        object.__setattr__(self, "prepared_hash", text_fingerprint(self.prepared_text))

    def manifest(self) -> dict:
        return {**self.source.manifest(), "prepared_hash": self.prepared_hash,
                "transformations": list(self.transformations), "transformation_version": TRANSFORMATION_VERSION,
                "document_class": self.document_class}


def _structure(text):
    clean = without_comments(text)
    classes, begins, ends = tuple(_CLASS.finditer(clean)), tuple(_BEGIN.finditer(clean)), tuple(_END.finditer(clean))
    if (len(classes) != 1 or len(begins) != 1 or len(ends) != 1
            or not classes[0].start() < begins[0].start() < ends[0].start()):
        raise TemplateError("Expected one document class and ordered document boundaries")
    if clean[ends[0].end():].strip():
        raise TemplateError("Unexpected content after the document environment")
    # Check literal grouping and nested environments, not expanded TeX. Macro-
    # constructed environments and verbatim content need later compiler checks.
    depth = slash_count = 0
    for char in clean:
        if slash_count % 2 == 0:
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth < 0:
                    raise TemplateError("Unbalanced literal LaTeX braces")
        slash_count = slash_count + 1 if char == "\\" else 0
    if depth:
        raise TemplateError("Unbalanced literal LaTeX braces")
    stack = []
    for match in _ENVIRONMENT.finditer(clean[begins[0].start():ends[0].end()]):
        action, name = match.groups()
        if action == "begin":
            stack.append(name)
        elif not stack or stack.pop() != name:
            raise TemplateError("Unbalanced literal LaTeX environments")
    if stack:
        raise TemplateError("Unbalanced literal LaTeX environments")
    return clean, classes[0].group(1).strip(), begins[0], ends[0]


def _assets(source, clean):
    warnings = []
    for match in _ASSET.finditer(clean):
        reference = match[1]
        # Validation only: do not read external files, execute commands or expand macros.
        if source.path is None or "\\" in reference or "#" in reference:
            warnings.append("Referenced asset cannot be resolved structurally")
            continue
        path = source.path.parent / reference
        candidates = [path]
        if not path.suffix:
            candidates += [path.with_suffix(s) for s in (".tex", ".pdf", ".png", ".jpg", ".jpeg", ".eps")]
        try:
            if not any(item.is_file() for item in candidates):
                warnings.append("Referenced LaTeX asset is missing or unavailable")
        except OSError:
            warnings.append("Referenced LaTeX asset is unavailable")
    return tuple(dict.fromkeys(warnings))


def inspect_template(source: MaterialSource, *, cv=False, annotated=False) -> ApplicationTemplateSnapshot:
    clean, document_class, begin, end = _structure(source.text)
    if document_class not in ({"article"} if cv else {"article", "letter"}):
        raise TemplateError("Unsupported document class for the established application templates")
    preamble, body = clean[:begin.start()], clean[begin.end():end.start()]
    packages = tuple(p.strip() for group in _PACKAGE.findall(preamble) for p in group.split(","))
    slots: tuple[str, ...] = ()
    prepared = source.text
    transformations: tuple[str, ...] = ()
    if cv:
        if not body.strip():
            raise TemplateError("Master CV body is empty")
        definitions = tuple(_MACRO.finditer(clean))
        colour_supported = any(p in {"color", "xcolor"} for p in packages)
        if definitions:
            if (len(definitions) != 1 or definitions[0].start() >= begin.start()
                    or not _COMPATIBLE.match(clean, definitions[0].start()) or not colour_supported):
                raise TemplateError("Existing AI revision macro is incompatible or its colour support is not explicit")
        else:
            # Add the exact P04 macro to a derived source, not to the user's file.
            insertion = ("" if colour_supported else r"\usepackage{xcolor}" + "\n") + REVISION_MACRO + "\n"
            if begin.start() and prepared[begin.start()-1] != "\n":
                insertion = "\n" + insertion
            prepared = prepared[:begin.start()] + insertion + prepared[begin.start():]
            transformations = (("add_revision_macro",) if colour_supported else
                               ("add_xcolor_package", "add_revision_macro"))
    elif not annotated:
        if document_class == "article":
            slots = tuple(name for name, pattern in _ARTICLE_SLOTS if pattern.search(body))
            if len(slots) != len(_ARTICLE_SLOTS):
                raise TemplateError("Article letter template requires recipient, job and letter-body placeholders")
        elif not all(re.search(pattern, body) for pattern in (
                r"\\begin\s*\{letter\}\s*\{", r"\\opening\s*\{", r"\\closing\s*\{",
                r"\\end\s*\{letter\}")):
            # A signature-only closure is also supported by the legacy P07
            # contract, but a letter must have an explicit opening and envelope.
            if not all(re.search(pattern, body) for pattern in (
                    r"\\begin\s*\{letter\}\s*\{", r"\\opening\s*\{", r"\\end\s*\{letter\}")):
                raise TemplateError("Letter template requires letter environment and opening")
        else:
            slots = ("letter_environment",)
    elif not body.strip():
        raise TemplateError("Annotated letter has no document body")
    commands = tuple(dict.fromkeys(next(part for part in match if part)
                                   for match in _CUSTOM_COMMAND.findall(preamble)))
    return ApplicationTemplateSnapshot(source, document_class, packages, slots, prepared, transformations,
                                       _assets(source, clean), commands)


def has_body_comments(source: MaterialSource) -> bool:
    """Presence only; interpretation of editorial annotations is a later stage."""
    clean, _, begin, end = _structure(source.text)
    original_body = source.text[begin.end():end.start()]
    return any(a != b for a, b in zip(original_body, clean[begin.end():end.start()]))
