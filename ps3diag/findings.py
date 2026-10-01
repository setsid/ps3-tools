SEVERITIES = ("error", "warn", "info")

SEVERITY_WORDS = {
    "error": "problem",
    "warn": "worth checking",
    "info": "for information",
}

SEVERITY_LABELS = {
    "error": "Problem",
    "warn": "Worth checking",
    "info": "Information",
}

SEVERITY_ORDER = {name: index for index, name in enumerate(SEVERITIES)}


class Finding:
    __slots__ = ("rule_id", "severity", "title", "explanation", "fix",
                 "evidence", "category")

    def __init__(self, rule_id, severity, title, explanation, fix="",
                 evidence=(), category=""):
        if severity not in SEVERITIES:
            severity = "info"
        self.rule_id = rule_id
        self.severity = severity
        self.title = title
        self.explanation = explanation
        self.fix = fix or ""
        self.evidence = [str(item) for item in (evidence or ())]
        self.category = category or ""

    def to_dict(self):
        return {
            "rule_id": self.rule_id,
            "severity": self.severity,
            "title": self.title,
            "explanation": self.explanation,
            "fix": self.fix,
            "evidence": list(self.evidence),
            "category": self.category,
        }

    def __repr__(self):
        return f"<Finding {self.severity} {self.rule_id}>"


def normalise(item):
    if isinstance(item, Finding):
        return item
    if isinstance(item, dict):
        return Finding(
            item.get("rule_id", ""), item.get("severity", "info"),
            item.get("title", ""), item.get("explanation", ""),
            item.get("fix", ""), item.get("evidence", ()),
            item.get("category", ""))
    return Finding(
        getattr(item, "rule_id", ""), getattr(item, "severity", "info"),
        getattr(item, "title", ""), getattr(item, "explanation", ""),
        getattr(item, "fix", ""), getattr(item, "evidence", ()),
        getattr(item, "category", ""))


def sort_findings(findings):
    return sorted((normalise(item) for item in findings),
                  key=lambda item: (SEVERITY_ORDER.get(item.severity, 9),
                                    item.rule_id, item.title))
