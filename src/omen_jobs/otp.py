"""Application security codes.

Greenhouse and several other systems email a short code partway through a
submission and ask for it back before the application counts. That means
leaving the form, finding the mail, copying a code that expires, and
returning - and losing the application if the code times out first.

This reads the code from the user's own mail so the field can be filled
without the round trip. Two rules make that safe to automate:

- Only codes tied to a job application are matched, by requiring the
  message to be about an application and to come from a known ATS sender.
- Only recent ones. A code from an hour ago is expired, and typing a
  stale code is worse than typing none.

Fetching the code is clerical: it exists because the user already pressed
submit. Pressing submit again is not done here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from omen_jobs.core.clock import utcnow
from omen_jobs.core.logging import get_logger

log = get_logger(__name__)

# Codes expire quickly. Anything older is worse than useless - it looks
# like a valid attempt and fails.
MAX_CODE_AGE = timedelta(minutes=15)

# Senders that issue application codes. Requiring one of these stops a
# code being lifted out of an unrelated message.
TRUSTED_SENDERS = (
    "greenhouse-mail.io",
    "greenhouse.io",
    "myworkday.com",
    "workday.com",
    "icims.com",
    "smartrecruiters.com",
)

_SUBJECT = re.compile(r"security code|verification code|one[- ]time|access code", re.I)

# 4-8 alphanumerics with at least one digit, which is what these codes
# look like. Requiring a digit stops ordinary words matching.
_CODE = re.compile(r"\b(?=[A-Za-z0-9]{4,8}\b)(?=[^\s]*\d)[A-Za-z0-9]{4,8}\b")

_CODE_CONTEXT = re.compile(
    r"(?:code(?:\s+into[^:]*)?[:\s]+|paste this code[^:]*[:\s]+)([A-Za-z0-9]{4,8})\b",
    re.I,
)


@dataclass(slots=True)
class SecurityCode:
    """A code found in the user's mail.

    Args:
        code: The code itself.
        company: Who asked for it, when the subject names them.
        sender: The sending address.
        received: When it arrived.
        subject: The message subject.
    """

    code: str
    company: str = ""
    sender: str = ""
    received: datetime | None = None
    subject: str = ""

    @property
    def is_fresh(self) -> bool:
        """Whether the code is recent enough to still work."""
        if self.received is None:
            return False
        return (utcnow() - self.received) <= MAX_CODE_AGE


def is_code_message(sender: str, subject: str) -> bool:
    """Whether a message plausibly carries an application code.

    Both conditions must hold. A subject alone would match a bank's
    one-time password; a sender alone would match every ATS notification.

    Args:
        sender: The From address.
        subject: The message subject.

    Returns:
        ``True`` if the message should be searched for a code.
    """
    lowered_sender = (sender or "").lower()
    if not any(domain in lowered_sender for domain in TRUSTED_SENDERS):
        return False
    return bool(_SUBJECT.search(subject or ""))


def extract_code(text: str) -> str:
    """Pull the code out of a message body.

    Prefers a code that follows an explicit "code:" phrase, since the
    body also contains dates, addresses, and tracking ids that satisfy a
    bare pattern.

    Args:
        text: The message body or snippet.

    Returns:
        The code, or "" when none is confidently identifiable.
    """
    if not text:
        return ""

    contextual = _CODE_CONTEXT.search(text)
    if contextual:
        return contextual.group(1)

    # Fall back to the first plausible token, but only in a message short
    # enough that it is unlikely to be anything else.
    if len(text) < 600:
        loose = _CODE.search(text)
        if loose:
            return loose.group(0)
    return ""


def company_from_subject(subject: str) -> str:
    """Return the employer named in a code email's subject, if any."""
    match = re.search(r"application to ([A-Za-z0-9 .&'-]{2,40})", subject or "", re.I)
    return match.group(1).strip() if match else ""


def pick(codes: list[SecurityCode], *, company: str = "") -> SecurityCode | None:
    """Choose the code to use.

    Args:
        codes: Candidates, newest first.
        company: Employer to prefer, when known.

    Returns:
        The best fresh match, or ``None``.
    """
    fresh = [c for c in codes if c.is_fresh]
    if not fresh:
        log.info("otp.none_fresh", candidates=len(codes))
        return None

    if company:
        needle = company.strip().lower()
        for candidate in fresh:
            if needle and needle in candidate.company.lower():
                return candidate
        # A code for a different employer is the wrong code, even if it
        # is the only fresh one available.
        log.info("otp.no_match_for_company", company=company, fresh=len(fresh))
        return None

    return fresh[0]


def parse_messages(messages: list[dict[str, Any]]) -> list[SecurityCode]:
    """Build codes from Gmail message dicts.

    Args:
        messages: Message mappings with sender, subject, snippet, date.

    Returns:
        Codes found, newest first.
    """
    codes: list[SecurityCode] = []
    for message in messages:
        sender = str(message.get("sender", ""))
        subject = str(message.get("subject", ""))
        if not is_code_message(sender, subject):
            continue

        body = str(message.get("plaintextBody") or message.get("snippet") or "")
        code = extract_code(body)
        if not code:
            continue

        codes.append(
            SecurityCode(
                code=code,
                company=company_from_subject(subject),
                sender=sender,
                received=_parse_date(message.get("date")),
                subject=subject,
            )
        )

    codes.sort(key=lambda c: c.received or utcnow() - timedelta(days=365), reverse=True)
    return codes


def _parse_date(value: Any) -> datetime | None:
    """Parse a Gmail timestamp into an aware datetime."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        from datetime import UTC

        return parsed.replace(tzinfo=UTC)
    return parsed


__all__ = [
    "MAX_CODE_AGE",
    "TRUSTED_SENDERS",
    "SecurityCode",
    "company_from_subject",
    "extract_code",
    "is_code_message",
    "parse_messages",
    "pick",
]
