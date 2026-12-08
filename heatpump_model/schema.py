"""Editable input schema for the heat pump feasibility model.

Every number the model consumes is represented as an `Input` record with
explicit provenance (source, reference year, confidence status) instead of
a bare number sitting in code. This is the model's single input inventory:
fill in `value` as real data becomes available and the calculation engine
picks it up automatically — nothing else needs to change.

Design rule that the rest of this package depends on:
    Missing data is `value=None`. It is NEVER silently treated as zero.
    A calculation that needs a missing input raises `MissingInputError`
    naming the exact input, rather than quietly computing a wrong number.
    If zero is genuinely the right assumption for an input (e.g. "no
    additional fixed electricity charges"), that is recorded explicitly as
    value=0.0 with status=ASSUMPTION and a note — a *visible* choice, not a
    default baked into the arithmetic.
"""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Iterable, List, Optional


class InputGroup(str, Enum):
    TECHNICAL_ENERGY = "Technical and energy"
    ENERGY_PRICES_OPEX = "Energy prices and operating costs"
    INVESTMENT_IMPLEMENTATION = "Investment and implementation"
    SHARED_SAVINGS_CONTRACT = "Shared-savings contract"
    GRANT = "Grant"
    DEBT_EQUITY = "Debt and equity"
    TAX_VALUATION = "Tax and valuation"
    EMISSIONS = "Emissions (CO2)"


class InputStatus(str, Enum):
    CONFIRMED = "confirmed"
    ESTIMATE = "estimate"
    ASSUMPTION = "assumption"
    TBD = "TBD"


class MissingInputError(KeyError):
    """Raised when a calculation needs an input whose value is None."""


@dataclass(frozen=True)
class Input:
    id: str
    label: str
    group: InputGroup
    value: Optional[Any]
    unit: str
    source: Optional[str] = None
    reference_year: Optional[int] = None
    status: InputStatus = InputStatus.TBD
    low: Optional[float] = None
    high: Optional[float] = None
    notes: Optional[str] = None

    def with_value(self, value: Optional[Any]) -> "Input":
        """Return a copy of this input with a different value.

        Used by the sensitivity module to rerun the engine with one input
        changed, without mutating the shared base InputSet.
        """
        return dataclasses.replace(self, value=value)


class InputSet:
    """A registry of Inputs, keyed by id.

    This is what calculation functions are handed. It never returns a
    fabricated number for a missing input: `.value()` returns None,
    `.require()` raises `MissingInputError`.
    """

    def __init__(self, inputs: Iterable[Input]):
        self._inputs: Dict[str, Input] = {}
        for inp in inputs:
            if inp.id in self._inputs:
                raise ValueError(f"Duplicate input id: {inp.id!r}")
            self._inputs[inp.id] = inp

    def __iter__(self):
        return iter(self._inputs.values())

    def __len__(self) -> int:
        return len(self._inputs)

    def __contains__(self, input_id: str) -> bool:
        return input_id in self._inputs

    def get_input(self, input_id: str) -> Input:
        try:
            return self._inputs[input_id]
        except KeyError:
            raise KeyError(f"Unknown input id: {input_id!r}") from None

    def value(self, input_id: str) -> Optional[Any]:
        """Raw value for an input — may legitimately be None."""
        return self.get_input(input_id).value

    def require(self, input_id: str) -> Any:
        """Value for an input, raising MissingInputError if it is None."""
        inp = self.get_input(input_id)
        if inp.value is None:
            raise MissingInputError(
                f"Input '{inp.id}' ({inp.label}) is missing "
                f"(status={inp.status.value}). Supply a value, or an "
                f"explicit assumption with status=assumption, before "
                f"running this calculation."
            )
        return inp.value

    def by_group(self, group: InputGroup) -> List[Input]:
        return [i for i in self._inputs.values() if i.group == group]

    def missing(self) -> List[Input]:
        """All inputs whose value is currently None (TBD or otherwise)."""
        return [i for i in self._inputs.values() if i.value is None]

    def status_counts(self) -> Dict[str, int]:
        counts: Dict[str, int] = {s.value: 0 for s in InputStatus}
        for i in self._inputs.values():
            counts[i.status.value] += 1
        return counts

    def with_overrides(self, overrides: Dict[str, Optional[Any]]) -> "InputSet":
        """Return a new InputSet with the given ids replaced by new values.

        Used by the sensitivity module. Does not mutate this InputSet.
        """
        unknown = set(overrides) - set(self._inputs)
        if unknown:
            raise KeyError(f"Unknown input id(s) in overrides: {sorted(unknown)}")
        new_inputs = [
            inp.with_value(overrides[inp.id]) if inp.id in overrides else inp
            for inp in self._inputs.values()
        ]
        return InputSet(new_inputs)

    def to_records(self) -> List[Dict[str, Any]]:
        """Flat list of dicts — one row per input, for the Inputs Excel sheet
        or a pandas DataFrame."""
        return [
            {
                "id": i.id,
                "label": i.label,
                "group": i.group.value,
                "value": i.value,
                "unit": i.unit,
                "source": i.source,
                "reference_year": i.reference_year,
                "status": i.status.value,
                "low": i.low,
                "high": i.high,
                "notes": i.notes,
            }
            for i in self._inputs.values()
        ]
