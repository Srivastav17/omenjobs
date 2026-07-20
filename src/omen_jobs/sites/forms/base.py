"""Application form filling.

Fills what it can identify with confidence and stops at everything else.

The stopping is the important part. A form field that cannot be mapped
with certainty is left blank and reported, because a confidently wrong
answer reaches a real employer under the user's name and cannot be
recalled. The same applies to CAPTCHAs: this project does not solve them,
so their presence ends the automated portion of the run and hands the
open browser back.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class FieldKind(StrEnum):
    """What sort of input a form field is."""

    TEXT = "text"
    EMAIL = "email"
    PHONE = "phone"
    FILE = "file"
    SELECT = "select"
    COMBOBOX = "combobox"   # react-select and friends: typed, then committed
    TEXTAREA = "textarea"
    CHECKBOX = "checkbox"
    UNKNOWN = "unknown"


@dataclass(slots=True)
class FormField:
    """One field discovered on an application form.

    Args:
        selector: CSS selector locating the field.
        label: The visible label, as a human would read it.
        kind: What sort of input it is.
        required: Whether the form marks it mandatory.
        options: Choices, for selects.
    """

    selector: str
    label: str
    kind: FieldKind = FieldKind.UNKNOWN
    required: bool = False
    options: list[str] = field(default_factory=list)


@dataclass(slots=True)
class PlannedEntry:
    """A value this tool intends to put into a field.

    Args:
        field: The target field.
        value: What will be entered. A path, for file inputs.
        source: Where the value came from, shown in the preview so the
            user can judge whether to trust it.
    """

    field: FormField
    value: str
    source: str = "profile"


@dataclass(slots=True)
class FillPlan:
    """Everything the filler intends to do, and what it cannot do.

    Args:
        entries: Fields that will be filled, with their values.
        unmapped: Fields left blank because no confident value existed.
        blockers: Reasons the run cannot proceed to submission.
    """

    entries: list[PlannedEntry] = field(default_factory=list)
    unmapped: list[FormField] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)

    @property
    def required_unmapped(self) -> list[FormField]:
        """Mandatory fields with no value, which the user must complete."""
        return [f for f in self.unmapped if f.required]

    @property
    def can_submit(self) -> bool:
        """Whether submission could even be attempted.

        False whenever a blocker exists or a mandatory field is unfilled -
        submitting an incomplete form wastes the application.
        """
        return not self.blockers and not self.required_unmapped


__all__ = ["FieldKind", "FillPlan", "FormField", "PlannedEntry"]
