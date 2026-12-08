"""Read-only, profile-scoped views over the frozen revision knowledge."""
from collections import Counter
import json
import re
from pathlib import Path

from jsonschema import Draft202012Validator

SCHEMAS = Path(__file__).resolve().parents[1] / "schemas"
# Changing the public display names here does not change the source data or links.
ALIASES = {"prof_a": "Prof Z", "prof_b": "Prof P"}
_IDENTIFIERS = [(pid, re.compile(re.escape(alias), re.I)) for pid, alias in ALIASES.items()]

# Each match is evidence that the rule is relevant to this selection, not that
# an edit is required. In ties, curated order is retained.
_CUES = {
    "JZ-R001": r"\b(?:it|this|that|these|they|procedure|actor|referent)\b",
    "JZ-R002": r"(?i:\b(?:term|denote[sd]?|abbreviation|acronym|shorthand|namely|referred to as)\b)|\b[A-Z]{2,}\b",
    "JZ-R003": r"\b(?:all|any|always|never|every|universally|generalize[sd]?|test set|unseen|demonstrates|proves?)\b",
    "JZ-R004": r"\b(?:mean|averag\w*|aggregation|per[- ]sentence|minimum|metric|rate|compared|correlat\w*|label|better|worse|outperform\w*)\b",
    "JZ-R005": r"\b(?:in order to|due to the fact that|in other words|redundant|again|also|repeatedly)\b",
    "JZ-R006": r"\\cite(?:p|t)?\s*\{",
    "LP-R001": r"\b(?:parameter|bound|minimum|maximum|at least|at most|constraint|criterion|procedure|k|unit)\b",
    "LP-R002": r"\b(?:notation|symbol|denote[sd]?|label|variable|caption|header|reference|it|this)\b",
    "LP-R005": r"\b(?:all|any|always|never|every|universally|untested|proves?|generaliz\w*|better|worse|outperform\w*)\b",
    "LP-R006": r"\b(?:split|reference|generated|outputs?|subset|threshold|dataset|provenance|sampled)\b",
    "LP-R007": r"\b(?:in order to|due to the fact that|in other words|again|also|repeatedly|furthermore)\b",
}
_PATTERNS = {rid: re.compile(pattern, 0 if rid == "JZ-R002" else re.I) for rid, pattern in _CUES.items()}
_PROMPT_FIELDS = ("rule_id", "title", "scope", "instruction", "applies_when", "do_not_apply_when",
                  "review_status", "missing_context_action")
_RULE_FIELDS = _PROMPT_FIELDS + ("interpretation", "supporting_evidence_ids", "support_description",
                                 "rationale_source", "suggested_for_sentence_demo", "evidence_count_caveat")


def public_text(value: str) -> str:
    """Replace reviewer identifiers only in material intended for display."""
    for profile_id, pattern in _IDENTIFIERS:
        value = pattern.sub(ALIASES[profile_id], value)
    return value


def introduces_reviewer_name(original: str, revision: str) -> bool:
    """A generated replacement may preserve names that the author already wrote."""
    for _, pattern in _IDENTIFIERS:
        existing = Counter(m.group().casefold() for m in pattern.finditer(original))
        proposed = Counter(m.group().casefold() for m in pattern.finditer(revision))
        if proposed - existing:
            return True
    return False


def _public(value):
    if isinstance(value, str):
        return public_text(value)
    if isinstance(value, dict):
        return {key: _public(child) for key, child in value.items()}
    if isinstance(value, list):
        return [_public(child) for child in value]
    return value


def _fields(record, keys):
    return {key: record[key] for key in keys if key in record}


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _unique(records, key):
    by_id = {}
    for record in records:
        identity = record[key]
        if identity in by_id:
            raise ValueError(f"Duplicate {key} {identity}.")
        by_id[identity] = record
    return by_id


def _public_evidence(e, source_index):
    record = _fields(e, ("evidence_id", "profile_id", "data_origin", "paper_id", "title", "review_status",
                         "evidence_type", "before_text", "after_text", "comment_text", "before_source",
                         "after_source", "proposed_rationale", "observed_change", "observed_outcome",
                         "attribution_basis", "attribution_limit", "rationale_source", "requires_content_review",
                         "limitations", "supporting_rule_ids", "overlaps_with", "feedback_polarity"))
    contexts = e.get("contexts", [])
    record["contexts"] = list(contexts.values()) if isinstance(contexts, dict) else list(contexts)
    record["occurrences"] = []
    sources = [record.get("before_source"), record.get("after_source"), *record["contexts"]]
    for occ in e["occurrences"]:
        occurrence = _fields(occ, ("occurrence_id", "source_activity", "source", "context", "inside_percent_comment",
                                  "inside_comment_environment"))
        record["occurrences"].append(occurrence)
        sources.extend([occurrence.get("source"), occurrence.get("context")])
    for source in sources:
        if source is None:
            continue
        indexed = source_index.get(source["source_id"])
        if (not indexed or indexed["file_path"] != source["file_path"]
                or ("source_sha256" in source and source["source_sha256"] != indexed["file_sha256"])):
            raise ValueError(f"Unresolved source in {e['evidence_id']}.")
    scrubbed = _public(record)
    scrubbed["display_redacted"] = scrubbed != record
    return scrubbed


class KnowledgeStore:
    def __init__(self, knowledge_dir: Path, mode="candidate_demo"):
        if mode not in {"candidate_demo", "approved_only"}:
            raise ValueError("Unknown knowledge mode.")
        self.directory = Path(knowledge_dir).resolve()
        self.mode = mode
        self._summaries = {}
        self._rules = {}
        self._evidence = {}
        self._curated = {}
        manifest = _read(self.directory / "manifest.json")
        if manifest["schema_version"] != "2.0" or manifest["data_origin"] not in {"synthetic", "real"}:
            raise ValueError("Expected a schema 2.0 knowledge bundle.")
        profiles = _unique(manifest["profiles"], "profile_id")
        if set(profiles) != set(ALIASES):
            raise ValueError("Expected both reviewer profiles.")
        profile_validator = Draft202012Validator(_read(SCHEMAS / "profile.schema.json"))
        evidence_validator = Draft202012Validator(_read(SCHEMAS / "evidence.schema.json"))
        all_ids = set()
        for pid, entry in profiles.items():
            profile = _read(self._path(entry["profile_path"]))
            profile_validator.validate(profile)
            if (pid, entry["profile_version"], entry["schema_version"]) != (
                    profile["profile_id"], profile["profile_version"], profile["schema_version"]):
                raise ValueError(f"Manifest metadata mismatch for {pid}.")
            if mode == "approved_only" and (profile["review_status"] != "approved" or not profile.get("owner_reviewed")):
                raise ValueError("KNOWLEDGE_MODE_UNAVAILABLE: This bundle contains candidate profiles.")
            source_index = _read(self._path(entry["source_index_path"]))
            if source_index["profile_id"] != pid or source_index["schema_version"] != "2.0":
                raise ValueError(f"Source index mismatch for {pid}.")
            sources = _unique(source_index["sources"], "source_id")
            records = []
            with self._path(entry["evidence_path"]).open(encoding="utf-8") as stream:
                for line in stream:
                    row = json.loads(line)
                    evidence_validator.validate(row)
                    if row["profile_id"] != pid:
                        raise ValueError(f"Evidence profile mismatch for {row['evidence_id']}.")
                    records.append(_public_evidence(row, sources))
            evidence = _unique(records, "evidence_id")
            rules = _unique((_public(_fields(rule, _RULE_FIELDS)) for rule in profile["rules"]), "rule_id")
            identifiers = set(evidence) | set(rules)
            prefix = "JZ-" if pid == "prof_a" else "LP-"
            if all_ids.intersection(identifiers) or any(not id_.startswith(prefix) for id_ in identifiers):
                raise ValueError(f"Unexpected or repeated identifier for {pid}.")
            all_ids.update(identifiers)
            for rule in rules.values():
                support = rule["supporting_evidence_ids"]
                if not support or len(set(support)) != len(support) or not set(support) <= evidence.keys():
                    raise ValueError(f"Invalid evidence links in {rule['rule_id']}.")
            for row in evidence.values():
                if not set(row.get("supporting_rule_ids", [])) <= rules.keys():
                    raise ValueError(f"Invalid rule links in {row['evidence_id']}.")
            if len(evidence) != entry["evidence_record_count"] or len(rules) != entry["rule_count"]:
                raise ValueError(f"Manifest count mismatch for {pid}.")
            self._rules[pid] = rules
            self._evidence[pid] = evidence
            curated = profile["suggested_sentence_rule_ids"]
            if len(curated) != len(set(curated)) or not set(curated) <= rules.keys():
                raise ValueError(f"Invalid sentence rule selection for {pid}.")
            self._curated[pid] = [
                rid for rid in curated if rules[rid]["scope"] in {"general_principle", "reviewer_preference"}
                and rules[rid]["review_status"] in ({"approved"} if mode == "approved_only" else {"candidate", "approved"})
                and any(evidence[eid]["review_status"] != "rejected" for eid in rules[rid]["supporting_evidence_ids"])
            ]
            if not self._curated[pid]:
                raise ValueError(f"KNOWLEDGE_MODE_UNAVAILABLE: No eligible sentence rules for {pid}.")
            self._summaries[pid] = {
                **_public(_fields(profile, ("profile_id", "profile_version", "review_status", "data_origin",
                                             "schema_version", "style_summary", "limitations"))),
                "display_name": ALIASES[pid], "rule_count": len(rules), "evidence_record_count": len(evidence),
            }

    def _path(self, entry):
        relative = Path(entry)
        if relative.is_absolute() or relative.parts[:1] != ("knowledge",) or ".." in relative.parts:
            raise ValueError("Invalid manifest knowledge path.")
        path = self.directory.joinpath(*relative.parts[1:]).resolve()
        if not path.is_relative_to(self.directory):
            raise ValueError("Manifest file outside the knowledge directory.")
        return path

    def list_profiles(self):
        return list(self._summaries.values())

    def profile(self, profile_id):
        return self._summaries[profile_id]

    def detail(self, profile_id):
        return {**self.profile(profile_id), "rules": list(self._rules[profile_id].values()),
                "evidence": list(self._evidence[profile_id].values())}

    def select_rules(self, profile_id, selected_text, context_before="", context_after=""):
        # Anchor routing to the requested selection. Nearby text is available to
        # the provider to resolve referents and check applicability separately.
        eligible = self._curated[profile_id]
        scores = {}
        for rid in eligible:
            pattern = _PATTERNS.get(rid)
            if pattern:
                matches = {match.group().lower() for match in pattern.finditer(selected_text)}
                if matches:
                    scores[rid] = len(matches)
        selected = sorted(scores, key=scores.get, reverse=True)[:3]
        if not selected:
            # Broad clarity rule; the model may still choose no_change.
            selected = eligible[:1]
        return [_fields(self._rules[profile_id][rid], _PROMPT_FIELDS) for rid in selected]

    def rule_evidence(self, profile_id, rule_ids):
        return [self._rules[profile_id][rid] for rid in rule_ids]
