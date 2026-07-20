"""Application form adapters."""

from omen_jobs.sites.forms.base import FieldKind, FillPlan, FormField, PlannedEntry
from omen_jobs.sites.forms.generic import GenericForm
from omen_jobs.sites.forms.greenhouse import GreenhouseForm

#: Form adapters by site slug. Sites absent from here have no form
#: automation, and applying to them stays fully manual.
FORM_ADAPTERS = {GreenhouseForm.slug: GreenhouseForm}

__all__ = [
    "FORM_ADAPTERS",
    "FieldKind",
    "FillPlan",
    "FormField",
    "GenericForm",
    "GreenhouseForm",
    "PlannedEntry",
]
