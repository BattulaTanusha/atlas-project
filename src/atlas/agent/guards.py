"""Content validation and redaction for agent boundaries."""

import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime

from atlas.observability import current_run_ids

_EMAIL = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.I)
_SSN = re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)")
_PHONE = re.compile(
    r"(?<!\w)(?:\+?1[\s.-]?)?(?:\(\d{3}\)|\d{3})[\s.-]?\d{3}[\s.-]?\d{4}(?!\w)"
)
_SECRET = re.compile(
    r"(?i)\b(?:sk-[a-z0-9_-]{16,}|bearer\s+[a-z0-9._~+/-]{16,}|"
    r"(?:api[_-]?key|token|password|secret|authorization)\s*[:=]\s*"
    r"[\"']?[a-z0-9._~+/-]{8,})"
)
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_MAX_TOOL_RESULT_CHARS = 1500
_MAX_OUTPUT_CHARS = 8000
GUARDRAIL_VERSION = "atlas-guards-v1"
logger = logging.getLogger(__name__)


class GuardViolation(ValueError):
    """Content violates an Atlas boundary policy."""


@dataclass(frozen=True, slots=True)
class GuardResult:
    text: str
    findings: tuple[str, ...] = ()
    model_text: str | None = None


def redact_sensitive_text(value: str) -> GuardResult:
    findings: list[str] = []
    redacted = value
    for label, pattern in (
        ("credential", _SECRET),
        ("ssn", _SSN),
        ("email", _EMAIL),
        ("phone", _PHONE),
    ):
        redacted, count = pattern.subn("[REDACTED]", redacted)
        if count:
            findings.append(label)
    return GuardResult(redacted, tuple(findings))


def _record_findings(boundary: str, findings: tuple[str, ...]) -> None:
    if findings:
        correlation_id, run_id = current_run_ids()
        logger.warning(
            "guardrail_audit",
            extra={
                "audit_event": {
                    "event": "guardrail_finding",
                    "policy_version": GUARDRAIL_VERSION,
                    "timestamp": datetime.now(UTC).isoformat(),
                    "boundary": boundary,
                    "finding_types": list(findings),
                    "correlation_id": correlation_id,
                    "run_id": run_id,
                }
            },
        )


def detect_injection(value: str) -> tuple[str, ...]:
    from atlas.agent.mcp_client import injection_patterns

    return injection_patterns(value)


def guard_user_input(value: object, *, max_chars: int = 8000) -> GuardResult:
    if not isinstance(value, str):
        raise GuardViolation("Input must be text.")
    normalized = value.strip()
    if not normalized:
        raise GuardViolation("Input must not be empty.")
    if len(normalized) > max_chars:
        raise GuardViolation(f"Input exceeds the {max_chars}-character limit.")
    if _CONTROL.search(normalized):
        raise GuardViolation("Input contains unsupported control characters.")
    redacted = redact_sensitive_text(normalized)
    injections = detect_injection(normalized)
    result = GuardResult(
        redacted.text,
        tuple((*redacted.findings, *(f"injection:{name}" for name in injections))),
    )
    _record_findings("input", result.findings)
    return result


def guard_tool_result(
    tool_name: str,
    value: object,
    *,
    max_chars: int = _MAX_TOOL_RESULT_CHARS,
) -> GuardResult:
    if max_chars < 1:
        raise ValueError("Tool result size limit must be positive.")
    redacted = redact_sensitive_text(str(value))
    bounded = redacted.text[:max_chars]
    if bounded.lstrip().startswith("UNTRUSTED MCP DATA."):
        findings = tuple(
            (
                *redacted.findings,
                *(f"injection:{name}" for name in detect_injection(bounded)),
            )
        )
        _record_findings("tool_result", findings)
        return GuardResult(bounded, findings, bounded)

    from atlas.agent.mcp_client import untrusted

    framed = untrusted(tool_name, bounded, max_response_chars=max_chars)
    findings = tuple(
        (*redacted.findings, *(f"injection:{name}" for name in framed.patterns))
    )
    _record_findings("tool_result", findings)
    return GuardResult(bounded, findings, framed.text)


def guard_final_output(value: object, *, max_chars: int = _MAX_OUTPUT_CHARS) -> str:
    if not isinstance(value, str):
        raise GuardViolation("The generated answer must be text.")
    if not value.strip():
        raise GuardViolation("The generated answer must not be empty.")
    if len(value) > max_chars:
        raise GuardViolation("The generated answer exceeds the output limit.")
    if _CONTROL.search(value):
        raise GuardViolation("The generated answer contains unsupported characters.")
    redacted = redact_sensitive_text(value)
    _record_findings("output", redacted.findings)
    return redacted.text


__all__ = [
    "GUARDRAIL_VERSION",
    "GuardResult",
    "GuardViolation",
    "detect_injection",
    "guard_final_output",
    "guard_tool_result",
    "guard_user_input",
    "redact_sensitive_text",
]
