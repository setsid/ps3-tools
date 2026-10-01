import json

from .findings import sort_findings

PASSES = (
    ("ps3diag.rules", ("run_rules",), "rule set"),
    ("ps3diag.patchstate", ("findings", "findings_for"), "known PSN fixes"),
    ("ps3diag.psnsafety", ("findings_for", "psn_findings"),
     "PSN safety check"),
)

ARTEFACT_PASSES = (
    ("ps3diag.patchstate", ("patch_state",), "patches/patch-state.json"),
    ("ps3diag.psnsafety", ("assessment",), "psn/safety.json"),
)


class Analysis:
    def __init__(self):
        self.findings = []
        self.broken_rules = []

    def counts(self):
        out = {}
        for finding in self.findings:
            out[finding.severity] = out.get(finding.severity, 0) + 1
        return out


def _load(module_name, names):
    module = __import__(module_name, fromlist=["__name__"])
    for name in names:
        found = getattr(module, name, None)
        if callable(found):
            return found
    raise AttributeError(
        f"{module_name} has none of {', '.join(names)}")


def analyse(artefacts):
    outcome = Analysis()
    collected = []

    for module_name, names, description in PASSES:
        try:
            call = _load(module_name, names)
        except (ImportError, AttributeError) as exc:
            outcome.broken_rules.append({
                "rule_id": module_name.rsplit(".", 1)[-1],
                "error": f"The {description} could not be loaded: {exc}",
            })
            continue
        try:
            result = call(artefacts)
        except Exception as exc:
            outcome.broken_rules.append({
                "rule_id": module_name.rsplit(".", 1)[-1],
                "error": f"The {description} failed: "
                         f"{exc.__class__.__name__}: {exc}",
            })
            continue
        if hasattr(result, "findings"):
            collected.extend(result.findings)
            outcome.broken_rules.extend(getattr(result, "broken_rules", []))
        elif result:
            collected.extend(result)

    for module_name, names, artefact_name in ARTEFACT_PASSES:
        try:
            call = _load(module_name, names)
            payload = call(artefacts)
        except (ImportError, AttributeError):
            continue
        except Exception as exc:
            outcome.broken_rules.append({
                "rule_id": artefact_name,
                "error": f"{exc.__class__.__name__}: {exc}",
            })
            continue
        if payload:
            artefacts.put(artefact_name,
                          json.dumps(payload, indent=2, sort_keys=True,
                                     default=str))

    outcome.findings = sort_findings(collected)
    return outcome
