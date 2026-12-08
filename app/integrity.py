"""Validate browser ranges and scientific text before offering a replacement."""
from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher
import json
from pathlib import Path
import re

from jsonschema import Draft202012Validator

from .knowledge import introduces_reviewer_name, public_text


class IntegrityError(ValueError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


class InputError(IntegrityError):
    pass


class ResultError(IntegrityError):
    pass


_PREFIX = "__RM_PROTECTED_"
_MARKER = re.compile(r"__RM_PROTECTED_[0-9]{3,}__")
_TEX_START = re.compile(r"[\\${}]")
_COMMAND = re.compile(r"\\(?:[a-zA-Z]+\*?|.)", re.DOTALL)
_CITATION = re.compile(r"\\(?:cite|citep|citet|ref|eqref)\*?(?:[ \t]*\[[^\[\]{}\\\n]*\]){0,2}[ \t]*\{[^{}\\\n]+\}")
_ENV = re.compile(r"\\begin\{([A-Za-z*]+)\}")
_WORDS = re.compile(r"\w+|[^\w\s]|\s+")
_NUMBER = re.compile(
    r"[+−-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][+−-]?\d+)?|[+−-]?\.\d+"
)
_UNIT = re.compile(
    r"[ \t]*(?:(?:[%‰°](?:[CF]\b)?)|(?:[kmgt]i?b|[kmgt]?hz|[fgmµμnu]?s|msec|sec|ms|"
    r"minutes?|mins?|hours?|hrs?|days?|years?|seconds?|milliseconds?|kilograms?|grams?|"
    r"kg|mg|µg|μg|g|km|cm|mm|nm|m|ml|liters?|watts?|kw|w|v|db|b|k|million|billion|"
    r"trillion|percentage\s+points?|percent)\b)", re.I,
)
_SCOPE = re.compile(
    r"\b(?:not|no|never|none|without|only|all|any|each|every|some|always|most|"
    r"at least|at most|may|might|could|can|must|likely|possibly|suggests?|"
    r"causes?|caus(?:al|es|ed)|due to|because|therefore|leads? to|results? in)\b|n['’]t\b", re.I,
)
_SCHEMA_PATH = Path(__file__).resolve().parents[1] / "schemas" / "generation.schema.json"
_GENERATION = Draft202012Validator(json.loads(_SCHEMA_PATH.read_text(encoding="utf-8")))


@dataclass(frozen=True)
class PreparedSelection:
    original: str
    selected_text: str
    context_before: str
    context_after: str
    protected: tuple[str, ...]


def _invalid_selection():
    return InputError("INVALID_SELECTION", "Select a nonempty passage in the current draft and try again.")


def _latex_error():
    return InputError("UNSUPPORTED_LATEX", "Select prose with complete inline math and citations. This selection contains unsupported or incomplete LaTeX.")


def _balanced_math_braces(body):
    depth = 0
    for match in re.finditer(r"\\.|[{}]", body):
        if match.group() == "{":
            depth += 1
        elif match.group() == "}":
            if not depth:
                return False
            depth -= 1
    return depth == 0


def _markup(document):
    """Yield start, end, supported for the restricted markup accepted by this editor."""
    pos = 0
    while match := _TEX_START.search(document, pos):
        start = match.start()
        env = _ENV.match(document, start)
        cite = _CITATION.match(document, start)
        supported = False
        if env:
            # Environments can contain nested TeX and whole paragraphs. Treat the
            # entire outer region as unsupported, including an incomplete one.
            name = re.escape(env.group(1))
            depth = 1
            pos = len(document)
            for boundary in re.finditer(r"\\(begin|end)\{" + name + r"\}", document[env.end():]):
                depth += 1 if boundary.group(1) == "begin" else -1
                if depth == 0:
                    pos = env.end() + boundary.end()
                    break
        elif cite:
            pos = cite.end()
            supported = True
        elif document.startswith(("\\(", "\\[", "$$", "$"), start):
            opener = next(x for x in ("\\(", "\\[", "$$", "$") if document.startswith(x, start))
            closer = {"\\(": "\\)", "\\[": "\\]", "$$": "$$", "$": "$"}[opener]
            body_start = start + len(opener)
            # Escaped dollars are part of the math body. Reject ambiguous nested
            # delimiter forms rather than treating a display as ordinary prose.
            end_match = re.search(r"(?<!\\)" + re.escape(closer), document[body_start:])
            pos = body_start + end_match.end() if end_match else len(document)
            body = document[body_start:pos - len(closer)] if end_match else ""
            supported = (bool(body.strip()) and opener in {"$", "\\("} and "\n" not in body
                         and _balanced_math_braces(body)
                         and not re.search(r"\\(?:begin\{|end\{|[()\[\]])|\$\$", body))
        elif document[start] == "\\":
            command = _COMMAND.match(document, start)
            pos = command.end() if command else start + 1
            supported = document[start:pos] in {r"\%", r"\$", r"\&", r"\#", r"\_", r"\{", r"\}"}
            if not supported:
                # The command and any attached argument remain one unsafe span.
                while arg := re.match(r"[ \t]*[\[{]", document[pos:]):
                    left = arg.group()[-1]
                    right = "]" if left == "[" else "}"
                    pos += arg.end()
                    depth = 1
                    while pos < len(document) and depth:
                        ch = document[pos]
                        if ch == "\\":
                            pos = min(len(document), pos + 2)
                            continue
                        pos += 1
                        depth += (ch == left) - (ch == right)
        else:
            # Raw TeX grouping is outside the supported prose syntax.
            pos = start + 1
            if document[start] == "{":
                depth = 1
                while pos < len(document) and depth:
                    ch = document[pos]
                    pos += 1
                    depth += (ch == "{") - (ch == "}")
        yield start, pos, supported


def _context(document, start, end, limit):
    # Restrict context to the selected paragraph(s), and give spare capacity
    # from a short side to the other side.
    before = re.split(r"\n[ \t\r]*\n", document[:start])[-1]
    after = re.split(r"\n[ \t\r]*\n", document[end:], maxsplit=1)[0]
    keep_before = min(len(before), max(limit // 2, limit - len(after)))
    return before[len(before) - keep_before:], after[:limit - keep_before]


def prepare_selection(document, selection_dict, max_context=4000):
    if not isinstance(document, str) or not isinstance(selection_dict, dict):
        raise _invalid_selection()
    start16, end16 = selection_dict.get("start_utf16"), selection_dict.get("end_utf16")
    if type(start16) is not int or type(end16) is not int:
        raise _invalid_selection()
    try:
        encoded = document.encode("utf-16-le")
        if not 0 <= start16 < end16 <= len(encoded) // 2:
            raise _invalid_selection()
        start = len(encoded[:2 * start16].decode("utf-16-le"))
        selected = encoded[2 * start16:2 * end16].decode("utf-16-le")
    except UnicodeError:
        raise _invalid_selection() from None
    if not selected.strip() or selected != selection_dict.get("text"):
        raise _invalid_selection()
    if _PREFIX in document:
        raise InputError("INVALID_SELECTION", "The draft contains a marker reserved for protected text.")
    end = start + len(selected)
    for row in re.finditer(r"(?m)^[ \t]*\|[^\n]*\|[ \t]*$", document):
        if row.start() < end and row.end() > start:
            raise _latex_error()
    protected = []
    parts = []
    cursor = start
    for left, right, supported in _markup(document):
        if left >= end:
            break
        if right <= start:
            continue
        if not supported or left < start or right > end:
            raise _latex_error()
        parts.extend((document[cursor:left], f"{_PREFIX}{len(protected):03d}__"))
        protected.append(document[left:right])
        cursor = right
    parts.append(document[cursor:end])
    before, after = _context(document, start, end, max_context)
    return PreparedSelection(selected, "".join(parts), before, after, tuple(protected))


def _numbers(text):
    result = []
    for match in _NUMBER.finditer(text):
        unit = _UNIT.match(text, match.end())
        result.append((match.group(), unit.group().strip() if unit else ""))
    return result


def _scope(text):
    return Counter(match.group().lower() for match in _SCOPE.finditer(text))


def _diff(original, revised):
    left, right = _WORDS.findall(original), _WORDS.findall(revised)
    segments = []
    for tag, a, b, c, d in SequenceMatcher(None, left, right).get_opcodes():
        if tag == "equal":
            segments.append({"op": "equal", "text": "".join(left[a:b])})
        else:
            if a < b:
                segments.append({"op": "delete", "text": "".join(left[a:b])})
            if c < d:
                segments.append({"op": "insert", "text": "".join(right[c:d])})
    return segments


def _bad_output():
    return ResultError("INVALID_MODEL_OUTPUT", "The response did not match the editing contract. Try again.")


def finalize_result(prepared, generation_dict, offered_ids):
    """Return a validated result, local integrity checks, and a reconstructible diff."""
    if not _GENERATION.is_valid(generation_dict):
        raise _bad_output()
    result = dict(generation_dict)
    status, candidate, applied = result["status"], result["revised_text"], result["applied_rule_ids"]
    if (not result["explanation"] or len(result["explanation"]) > 3
            or any(not item.strip() for key in ("explanation", "warnings", "missing_information")
                   for item in result[key])
            or len(set(applied)) != len(applied) or not set(applied).issubset(offered_ids)):
        raise _bad_output()
    if status == "revised":
        if not candidate.strip() or candidate == prepared.selected_text or not applied or result["missing_information"]:
            raise _bad_output()
    elif applied or candidate != prepared.selected_text or bool(result["missing_information"]) != (status == "needs_context"):
        raise _bad_output()

    # Preserve suggestions for inspection when numeric checks fail. A malformed
    # marker stream cannot be restored unambiguously, so show the original.
    existing = [f"{_PREFIX}{i:03d}__" for i in range(len(prepared.protected))]
    markers_ok = _MARKER.findall(candidate) == existing and candidate.count(_PREFIX) == len(existing)
    revised = prepared.original
    warnings = []
    if markers_ok:
        revised = _MARKER.sub(lambda m: prepared.protected[int(m.group()[len(_PREFIX):-2])], candidate)
    else:
        warnings.append("Protected math or citation markers changed. The original selection has been preserved.")
    if introduces_reviewer_name(prepared.original, revised):
        raise _bad_output()
    added_markup = bool(next(_markup(_MARKER.sub("", candidate)), None))
    if added_markup:
        warnings.append("The revision introduces new LaTeX markup. Review the original selection.")
    numeric_ok = _numbers(prepared.original) == _numbers(revised)
    if not numeric_ok:
        warnings.append("A numeric literal or unit changed. Check the original value before editing.")
    scope_ok = _scope(prepared.original) == _scope(revised)
    if not scope_ok:
        warnings.append("Review the change in scope, uncertainty, causality or negation.")
    result["revised_text"] = revised
    for key in ("explanation", "warnings", "missing_information"):
        result[key] = [public_text(item) for item in result[key]]
    integrity = {"allow_accept": status == "revised" and markers_ok and numeric_ok and not added_markup,
                 "protected_spans_ok": markers_ok and not added_markup, "numeric_content_ok": numeric_ok,
                 "scope_terms_changed": not scope_ok, "warnings": warnings}
    return result, integrity, _diff(prepared.original, revised)
