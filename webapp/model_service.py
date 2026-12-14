"""Bridge between the web API and ``heatpump_model``.

Responsibilities, and nothing more:
  * describe the editable inputs (type, bounds, units, provenance);
  * validate user overrides before they reach the engine;
  * run the engine (optionally sizing the loan to close the funding gap
    with the existing ``funding_gap.close_gap_with_loan``);
  * turn a ``ProjectionResult`` into plain JSON;
  * run small, bounded scenario grids by re-running the same engine.

No financial formula lives here. If a number on the website looks wrong,
the place to look is ``heatpump_model``, and the same number will show up
in the Excel export and in the model's own tests.
"""
from __future__ import annotations

import hashlib
import math
import re
import secrets
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from heatpump_model.default_inputs import build_default_inputs
from heatpump_model.emissions import compute_emissions
from heatpump_model.fuel_price import contract_gas_price, gas_price, uses_price_path
from heatpump_model.engine import ProjectionResult, real_discount_rate, run_projection
from heatpump_model.funding_gap import close_gap_with_loan, max_loan_at_dscr
from heatpump_model import investment_case as ic
from heatpump_model.schema import InputSet

MODEL_DIR = Path(__file__).resolve().parent.parent / "heatpump_model"

# Values the web app fills in for inputs that are still TBD in
# default_inputs.py, so the model can run. Shown as placeholders in the UI.
WEB_PLACEHOLDERS: Dict[str, Any] = {
    "corporate_overhead": 100_000.0,
}

MAX_GRID_POINTS = 41
ROUNDING_TOLERANCE_DKK = 5.0


def model_version() -> str:
    """Short hash of the engine source, so every result and saved scenario
    can be traced to the exact model code that produced it."""
    h = hashlib.sha256()
    for p in sorted(MODEL_DIR.glob("*.py")):
        h.update(p.name.encode())
        h.update(p.read_bytes())
    return h.hexdigest()[:12]


# ---------------------------------------------------------------------------
# Input specifications
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Spec:
    kind: str                      # number | int | bool | enum | text
    min: Optional[float] = None
    max: Optional[float] = None
    step: Optional[float] = None
    display: str = "plain"         # plain | pct | dkk
    editable: bool = True
    nullable: bool = False
    options: Tuple[str, ...] = field(default_factory=tuple)


def _dkk(lo: float = 0.0, hi: float = 1e9) -> Spec:
    return Spec("number", lo, hi, 1000, "dkk")


def _pct(lo: float, hi: float, step: float = 0.0005) -> Spec:
    return Spec("number", lo, hi, step, "pct")


SPECS: Dict[str, Spec] = {
    # Technical and energy
    "thermal_capacity_kw": Spec("number", 10, 100_000, 10),
    "equivalent_full_load_hours": Spec("number", 0, 8760, 10),
    "system_cop": Spec("number", 1.0, 8.0, 0.05),
    "cop_includes_auxiliary_electricity": Spec("bool", editable=False),
    "baseline_heating_efficiency": _pct(0.3, 1.2, 0.01),
    "baseline_fuel_type": Spec("text", editable=False),
    # Energy prices and operating costs
    "electricity_price": Spec("number", 0, 10_000, 1),
    "baseline_fuel_price": Spec("number", 0, 10_000, 1),
    "additional_customer_fixed_electricity_charges": _dkk(),
    "customer_paid_heat_pump_opex": _dkk(),
    "provider_paid_maintenance_cost": _dkk(),
    "provider_paid_insurance_cost": _dkk(),
    "provider_paid_repair_reserve_cost": _dkk(),
    "genuinely_avoidable_baseline_nonfuel_costs": _dkk(),
    "electricity_price_escalation": _pct(-0.2, 0.2),
    "fuel_price_escalation": _pct(-0.2, 0.2),
    "gas_price_path": Spec("enum", options=("constant_rate", "ens_projection", "historical_trend")),
    "gas_price_historical_real_escalation": _pct(-0.2, 0.2),
    "gas_price_co2_tax_path": Spec("bool"),
    "ets2_carbon_price": Spec("number", 0, 5000, 1),
    "ets2_start_year": Spec("int", 2025, 2040, 1),
    "payroll_annual": _dkk(),
    "payroll_escalation": _pct(-0.05, 0.2),
    "corporate_overhead": _dkk(),
    # Investment and implementation
    "capex_equipment": _dkk(),
    "capex_installation_integration": _dkk(),
    "capex_one_time_project_costs": _dkk(),
    "contingency_rate": _pct(0, 0.5, 0.005),
    "company_setup_costs": _dkk(),
    "initial_working_capital": _dkk(),
    "liquidity_reserve_target": _dkk(),
    "financing_fees_rate": _pct(0, 0.1),
    "vat_funding_required": _dkk(),
    "commissioning_delay_months": Spec("int", 0, 60, 1),
    # Shared-savings contract
    "savings_share_tier1": _pct(0, 1, 0.01),
    "savings_share_tier1_years": Spec("int", 0, 30, 1),
    "savings_share_tier2": _pct(0, 1, 0.01),
    "contract_duration_years": Spec("int", 1, 30, 1),
    "zero_fee_on_negative_savings": Spec("bool"),
    "baseline_price_basis": Spec("enum", options=("locked", "carbon_pass_through", "full_indexation")),
    # Grant
    "grant_eligible_cost": _dkk(),
    "grant_covers_contingency": Spec("bool"),
    "grant_rate": _pct(0, 1, 0.01),
    "grant_cap": Spec("number", 0, 1e9, 1000, "dkk", nullable=True),
    "grant_expected": Spec("bool"),
    "grant_payment_delay_months": Spec("int", 0, 60, 1),
    "grant_upfront_share": Spec("number", 0, 1, 0.01, "pct", nullable=True),
    "grant_balance_payment_years": Spec("int", 1, 20, 1, nullable=True),
    # Debt and equity
    "equity_contribution": _dkk(),
    "loan_amount": _dkk(),
    "loan_interest_rate": _pct(0, 0.3, 0.0025),
    "loan_tenor_years": Spec("int", 1, 30, 1),
    "loan_payment_frequency": Spec("enum", options=("annual",), editable=False),
    "loan_grace_period_years": Spec("int", 0, 10, 1),
    "loan_balloon_payment": _dkk(),
    "dscr_covenant": Spec("number", 1.0, 3.0, 0.01),
    "loan_repayment_method": Spec("enum", options=("equal_principal", "sculpted")),
    "sculpting_target_dscr": Spec("number", 1.0, 3.0, 0.01),
    "annual_working_capital_change": _dkk(-1e9, 1e9),
    # Tax and valuation
    "corporate_tax_rate": _pct(0, 0.6, 0.005),
    "depreciation_method": Spec("enum", options=("declining_balance", "straight_line")),
    "depreciation_years": Spec("int", 1, 50, 1, nullable=True),
    "depreciation_declining_rate": _pct(0.01, 1, 0.01),
    "discount_rate_project": _pct(0, 0.5, 0.0025),
    "analysis_horizon_years": Spec("int", 1, 40, 1),
    # Real terms, grant tax, end of contract (added 2026-12-14)
    "inflation_rate": _pct(-0.02, 0.15, 0.0025),
    "discount_rate_basis": Spec("enum", options=("nominal", "real")),
    "grant_tax_treatment": Spec("enum", options=("reduce_base", "taxable", "exempt")),
    "residual_value_method": Spec("enum", options=("linear_life", "none")),
    "technical_lifetime_years": Spec("int", 5, 50, 1),
    "residual_value_capture": _pct(0, 1, 0.05),
    "release_working_capital_at_end": Spec("bool"),
    "opex_uncertainty_factor": Spec("number", 0, 5, 0.05),
    # Emissions (CO2) -- feed emissions.py only, never the financial result
    "period0_calendar_year": Spec("int", 2024, 2060, 1),
    "baseline_fuel_emission_factor": Spec("number", 0, 1, 0.0001),
    "grid_emission_factor_override": Spec("number", 0, 1, 0.001, nullable=True),
    "co2_tax_net_2025": Spec("number", 0, 2000, 1),
    "co2_tax_net_2030": Spec("number", 0, 2000, 1),
}

# Scenario variables that are not single inputs.
VIRTUAL_VARIABLES = {
    "capex_total": "Core CAPEX (equipment + installation), keeping today's split",
    "om_total_pct": "Provider O&M as % of core CAPEX (maintenance + repair reserve, today's split)",
}


class ValidationError(ValueError):
    def __init__(self, errors: Dict[str, str]):
        super().__init__("; ".join(f"{k}: {v}" for k, v in errors.items()))
        self.errors = errors


# ---------------------------------------------------------------------------
# Web base case: the website opens on the 1.5 MW small case.
# The engine's own defaults (default_inputs.py, Excel export, model tests)
# are the 4 MW large case; only the website's starting point changes.
# Everything not listed here is as in default_inputs.py. All values are
# illustrative demonstration values.
# ---------------------------------------------------------------------------
LOAN_SMALL = 8_180_000.0
LOAN_LARGE = 18_460_000.0
ERH_CAP_RATE = 0.40

SMALL_CASE_OVERRIDES: Dict[str, Any] = {
    "thermal_capacity_kw": 1500.0,
    "capex_equipment": 5_400_000.0,
    "capex_installation_integration": 6_100_000.0,
    "grant_eligible_cost": 11_500_000.0,
    "provider_paid_maintenance_cost": 230_000.0,
    "provider_paid_repair_reserve_cost": 287_500.0,
    "grant_rate": 0.40,
    "grant_expected": 1,
    "grant_payment_delay_months": 12,
    "loan_repayment_method": "sculpted",
    "loan_amount": LOAN_SMALL,
}

# The engine defaults for the 4 MW large case, written out so that large-case
# scenarios keep their size whatever the website's base case is.
LARGE_CASE_OVERRIDES: Dict[str, Any] = {
    "thermal_capacity_kw": 4000.0,
    "capex_equipment": 13_200_000.0,
    "capex_installation_integration": 14_800_000.0,
    "grant_eligible_cost": 28_000_000.0,
    "provider_paid_maintenance_cost": 560_000.0,
    "provider_paid_repair_reserve_cost": 700_000.0,
    "grant_rate": 0.45,
    "grant_expected": 1,
    "grant_payment_delay_months": 0,
    "loan_repayment_method": "equal_principal",
    "loan_amount": LOAN_LARGE,
}


def engine_default_inputs() -> InputSet:
    """The model's own default inputs (4 MW large case) plus the web placeholders."""
    base = build_default_inputs()
    fill = {k: v for k, v in WEB_PLACEHOLDERS.items() if base.value(k) is None}
    return base.with_overrides(fill) if fill else base


def base_inputs() -> InputSet:
    """The website's base case: the 1.5 MW small case on top of the engine defaults."""
    return engine_default_inputs().with_overrides(SMALL_CASE_OVERRIDES)


BASE_SOURCE = "Web base case: 1.5 MW small case (illustrative demonstration values)."


def _base_note(input_id: str, base_raw: InputSet) -> str:
    """Note for an input the web base case overrides."""
    default = base_raw.value(input_id)
    return (f"Value set for the 1.5 MW small base case. The model's own default (4 MW large case, used by "
            f"the Excel workbook and the '4 MW large case' scenario) is {default!r}.")


def describe_inputs(include_notes: bool = True) -> Dict[str, Any]:
    base_raw = build_default_inputs()
    base = base_inputs()
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for inp in base:
        spec = SPECS.get(inp.id, Spec("text", editable=False))
        groups.setdefault(inp.group.value, []).append({
            "id": inp.id,
            "label": inp.label,
            "unit": inp.unit,
            "value": inp.value,
            "status": inp.status.value,
            "source": (BASE_SOURCE if inp.id in SMALL_CASE_OVERRIDES else inp.source),
            "reference_year": inp.reference_year,
            "notes": (_base_note(inp.id, base_raw) if inp.id in SMALL_CASE_OVERRIDES else inp.notes) if include_notes else None,
            "low": inp.low,
            "high": inp.high,
            "placeholder": base_raw.value(inp.id) is None and inp.id in WEB_PLACEHOLDERS,
            "spec": {
                "kind": spec.kind, "min": spec.min, "max": spec.max, "step": spec.step,
                "display": spec.display, "editable": spec.editable, "nullable": spec.nullable,
                "options": list(spec.options),
            },
        })
    return {
        "model_version": model_version(),
        "groups": [{"name": g, "inputs": items} for g, items in groups.items()],
        "virtual_variables": VIRTUAL_VARIABLES,
    }


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------
def _coerce(input_id: str, raw: Any) -> Any:
    spec = SPECS.get(input_id)
    if spec is None:
        raise ValueError("unknown input")
    if not spec.editable:
        raise ValueError("this input cannot be changed")
    if raw is None:
        if spec.nullable:
            return None
        raise ValueError("a value is required")
    if spec.kind == "bool":
        if raw in (True, False, 0, 1):
            return int(bool(raw))
        raise ValueError("must be 0 or 1")
    if spec.kind == "enum":
        if raw not in spec.options:
            raise ValueError(f"must be one of {', '.join(spec.options)}")
        return raw
    if spec.kind in ("number", "int"):
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise ValueError("must be a number")
        v = float(raw)
        if not math.isfinite(v):
            raise ValueError("must be a finite number")
        if spec.kind == "int":
            if abs(v - round(v)) > 1e-9:
                raise ValueError("must be a whole number")
            v = int(round(v))
        def shown(x: float) -> str:  # bounds in the units the user types
            return f"{x * 100:g}%" if spec.display == "pct" else f"{x:,.10g}"
        if spec.min is not None and v < spec.min:
            raise ValueError(f"must be at least {shown(spec.min)}")
        if spec.max is not None and v > spec.max:
            raise ValueError(f"must be at most {shown(spec.max)}")
        return v
    raise ValueError("this input cannot be changed")


def build_inputs(overrides: Dict[str, Any]) -> InputSet:
    if len(overrides) > len(SPECS):
        raise ValidationError({"overrides": "too many overrides"})
    errors: Dict[str, str] = {}
    clean: Dict[str, Any] = {}
    for k, v in overrides.items():
        try:
            clean[k] = _coerce(k, v)
        except ValueError as e:
            errors[k] = str(e)
    if errors:
        raise ValidationError(errors)
    inputs = base_inputs().with_overrides(clean)

    # Analysis horizon follows the contract (added 2026-10-01): unless the user
    # sets it explicitly, model every contract year and every loan year after
    # the commissioning delay -- so changing the contract length alone is enough.
    if "analysis_horizon_years" not in clean:
        delay_years = math.ceil((inputs.value("commissioning_delay_months") or 0) / 12)
        auto = max(int(inputs.value("contract_duration_years")), int(inputs.value("loan_tenor_years"))) + delay_years
        if auto != inputs.value("analysis_horizon_years"):
            inputs = inputs.with_overrides({"analysis_horizon_years": auto})

    # Cross-field checks the engine would otherwise reject or silently misread.
    tenor = inputs.value("loan_tenor_years")
    if inputs.value("loan_grace_period_years") > tenor:
        errors["loan_grace_period_years"] = "cannot exceed the loan tenor"
    if inputs.value("loan_balloon_payment") > inputs.value("loan_amount"):
        errors["loan_balloon_payment"] = "cannot exceed the loan amount"
    if inputs.value("depreciation_method") == "straight_line" and inputs.value("depreciation_years") is None:
        errors["depreciation_years"] = "required for straight-line depreciation"
    if inputs.value("savings_share_tier1_years") > inputs.value("contract_duration_years"):
        errors["savings_share_tier1_years"] = "cannot exceed the contract duration"
    if errors:
        raise ValidationError(errors)
    return inputs


# ---------------------------------------------------------------------------
# Running the engine
# ---------------------------------------------------------------------------
DSCR_MIN_DEBT_SERVICE = 1.0  # DKK; below this, debt service is a rounding residual


def _dscr(p: Any) -> Any:
    """DSCR for display: none when there is no real debt service in the year
    (a residual of a few øre would otherwise show a DSCR of 10^16)."""
    if p.total_debt_service < DSCR_MIN_DEBT_SERVICE:
        return None
    return _num(p.dscr)


def _num(x: Any) -> Any:
    if isinstance(x, float) and not math.isfinite(x):
        return None
    return x


def _resolve(inputs: InputSet, size_loan_to_gap: bool) -> Tuple[InputSet, Optional[float]]:
    if not size_loan_to_gap:
        return inputs, None
    loan = close_gap_with_loan(inputs).needed_loan_amount
    loan = max(0.0, round(loan, 0))
    return inputs.with_overrides({"loan_amount": loan}), loan


_PERIOD_LIST = re.compile(r"period\(s\) \[([0-9, ]+)\]")


def _label_periods(message: str, periods: List[Dict[str, Any]]) -> str:
    """Engine warnings count model periods (0 = investment); the website
    labels them as contract years. Rewrite so both say the same thing."""
    names = {pp["period"]: pp["label"] for pp in periods}
    def repl(m: "re.Match[str]") -> str:
        ids = [int(x) for x in m.group(1).replace(" ", "").split(",") if x]
        return ", ".join(names.get(i, f"period {i}") for i in ids)
    return _PERIOD_LIST.sub(repl, message)


def _gas_breakdown(inputs: InputSet, p: Any, delay_years: int) -> Dict[str, Any]:
    """Split the engine's gas price into commodity / CO2 tax / ETS2 for display."""
    if not p.is_operating or not uses_price_path(inputs):
        return {"gas_commodity": None, "gas_co2_tax": None, "gas_ets2": None, "year": None,
                "contract_gas_price": None}
    year = int(round(inputs.value("period0_calendar_year"))) + p.period
    g = gas_price(inputs, p.period - delay_years, year)
    return {"gas_commodity": g.commodity, "gas_co2_tax": g.co2_tax, "gas_ets2": g.ets2, "year": year,
            "contract_gas_price": contract_gas_price(inputs, g)}


def serialize(result: ProjectionResult, inputs: InputSet) -> Dict[str, Any]:
    if result.errors:
        return {"ok": False, "errors": result.errors, "missing_inputs": result.missing_inputs,
                "warnings": result.warnings}

    delay_years = next((p.period for p in result.periods if p.is_operating), 1) - 1
    periods = []
    for p in result.periods:
        contract_year = (p.period - delay_years) if p.contract_active else None
        label = "Investment" if p.period == 0 else (
            f"Year {contract_year}" if contract_year else ("Commissioning" if not p.is_operating else f"P{p.period}"))
        periods.append({
            "period": p.period, "label": label, "contract_year": contract_year,
            "is_operating": p.is_operating, "contract_active": p.contract_active,
            "revenue": p.provider_service_revenue, "savings_before_fee": _num(p.savings_before_fee),
            "customer_net_saving": _num(p.customer_net_saving),
            "baseline_cost": _num(p.baseline_comparable_cost),
            "hp_cost": _num(p.customer_heat_pump_cost_before_fee),
            "opex": p.provider_paid_operating_costs, "overhead": p.corporate_overhead,
            "payroll": getattr(p, "payroll", 0.0), "ebitda": p.ebitda, "depreciation": p.depreciation,
            "interest": p.debt_interest, "tax": p.tax, "net_income": p.net_income, "cfads": p.cfads,
            "principal": p.debt_principal_repayment, "debt_service": p.total_debt_service,
            "dscr": _dscr(p), "debt_closing": p.debt_closing,
            "cash_after_debt_service": (p.cfads - p.total_debt_service) if p.period > 0 else 0.0,
            "closing_cash": p.closing_cash, "capex": p.capex, "grant_cash": p.grant_cash_receipt,
            "unlevered_cf_post_grant": p.unlevered_cash_flow_post_grant,
            "gas_price": _num(p.baseline_fuel_price),
            **_gas_breakdown(inputs, p, delay_years),
        })

    hurdle = real_discount_rate(inputs)
    irr = result.project_irr_post_grant.value
    investor_pass = irr is not None and irr >= hurdle and (result.project_npv_post_grant or 0) > 0
    bank_pass = not result.covenant_breach_periods and result.min_dscr is not None
    serviced = [p for p in result.periods if p.total_debt_service > 0 and p.period > 0]
    loan_cleared = next((pp["label"] for pp in periods
                         if pp["period"] > 0 and pp["debt_closing"] < 1 and serviced), None)

    b, g, f = result.budget, result.grant, result.funding
    return {
        "ok": True,
        "summary": {
            "funding_requirement": f.funding_requirement, "equity": f.equity,
            "grant": f.grant_receipt, "loan": f.debt_drawdown, "funding_gap": f.funding_gap,
            "npv_pre_grant": _num(result.project_npv_pre_grant),
            "npv_post_grant": _num(result.project_npv_post_grant),
            "irr_pre_grant": _num(result.project_irr_pre_grant.value),
            "irr_post_grant": _num(irr),
            "irr_note": result.project_irr_post_grant.explanation,
            "min_dscr": _num(result.min_dscr), "min_dscr_period": result.min_dscr_period,
            "whole_period_dscr": _num(result.whole_period_dscr),
            "min_dscr_all": _num(result.min_dscr_all), "min_dscr_all_period": result.min_dscr_all_period,
            "avg_dscr": _num(result.avg_dscr), "avg_dscr_operating": _num(result.avg_dscr_operating),
            "price_basis": result.price_basis, "inflation_rate": _num(result.inflation_rate),
            "discount_rate_real": _num(result.discount_rate_used),
            "loan_rate_real": _num(result.loan_rate_real),
            "irr_post_grant_nominal": _num(result.project_irr_post_grant_nominal),
            "grant_tax_treatment": result.grant_tax_treatment,
            "residual_value": _num(result.residual_value),
            "working_capital_release": _num(result.working_capital_release),
            "dscr_covenant": result.dscr_covenant,
            "covenant_breach_periods": result.covenant_breach_periods,
            "min_cash": result.min_cash_balance, "min_cash_period": result.min_cash_balance_period,
            "cash_after_debt_service_total": sum(pp["cash_after_debt_service"] for pp in periods),
            "loan_cleared": loan_cleared,
            "discount_rate": hurdle,
            "repayment_method": inputs.value("loan_repayment_method"),
        },
        "viability": {
            "investor_test": investor_pass, "bank_test": bank_pass,
            "verdict": "Viable" if (investor_pass and bank_pass) else "Not viable",
            "hurdle": hurdle, "covenant": result.dscr_covenant,
        },
        "budget": {k: getattr(b, k) for k in (
            "equipment", "installation_integration", "one_time_project_costs", "contingency",
            "company_setup_costs", "initial_working_capital", "liquidity_reserve",
            "financing_fees", "vat_funding", "total")},
        "grant": {"eligible_cost": g.eligible_cost, "rate": g.grant_rate, "calculated": g.calculated_grant,
                  "capped": g.capped_grant, "expected": g.grant_expected, "cash": g.expected_cash},
        "energy": {"useful_heat_mwh": result.energy.useful_heat_mwh,
                   "electricity_mwh": result.energy.electricity_consumption_mwh,
                   "baseline_fuel_mwh": result.energy.baseline_fuel_consumption_mwh},
        "periods": periods,
        "warnings": [_label_periods(w, periods) for w in result.warnings],
        "emissions": _emissions(inputs, result, periods),
        "investment_case": _investment_case(inputs, result, periods),
    }


def _investment_case(inputs: InputSet, result: ProjectionResult, periods: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Sources & uses, payback and LCOH -- post-processing of this run only
    (formulas in heatpump_model.investment_case)."""
    rate = real_discount_rate(inputs)
    su = ic.sources_and_uses(result)
    pb = ic.payback(result, rate)
    lc = ic.levelized_cost_of_heat(result, rate)
    return {
        "sources_uses": {
            "uses": [{"label": k, "value": v} for k, v in su.uses],
            "sources": [{"label": k, "value": v} for k, v in su.sources],
            "total_uses": su.total_uses, "total_sources": su.total_sources,
            "unfunded": su.unfunded, "surplus": su.surplus,
        },
        "payback": {
            "simple_years": _num(pb.simple_years), "discounted_years": _num(pb.discounted_years),
            "cumulative": pb.cumulative, "cumulative_discounted": pb.cumulative_discounted,
            "labels": [pp["label"] for pp in periods], "note": pb.note, "discount_rate": rate,
        },
        "lcoh": {
            "heat_pump_pre_grant": _num(lc.heat_pump_pre_grant),
            "heat_pump_post_grant": _num(lc.heat_pump_post_grant),
            "gas_boiler": _num(lc.gas_boiler),
            "components_post_grant": [{"label": k, "value": v} for k, v in lc.components_post_grant],
            "years": lc.years, "discount_rate": lc.discount_rate, "notes": lc.notes,
        },
    }


def _emissions(inputs: InputSet, result: ProjectionResult, periods: List[Dict[str, Any]]) -> Dict[str, Any]:
    em = compute_emissions(inputs, result)
    if em.errors:
        return {"ok": False, "errors": em.errors}
    names = {pp["period"]: pp["label"] for pp in periods}
    return {
        "ok": True,
        "grid_basis": em.grid_basis,
        "first_year_saved_t": em.first_year_co2_saved_t,
        "total_saved_t": em.total_co2_saved_t,
        "total_baseline_t": em.total_baseline_emissions_t,
        "total_heat_pump_t": em.total_heat_pump_emissions_t,
        "reduction": _num(em.reduction_vs_baseline),
        "abatement_cost": _num(em.abatement_cost_dkk_per_t),
        "avoided_co2_tax_total": em.total_avoided_co2_tax,
        "notes": em.notes,
        "periods": [{
            "period": r.period, "label": names.get(r.period, f"P{r.period}"), "year": r.calendar_year,
            "grid_g_per_kwh": r.grid_emission_factor_t_per_mwh * 1000,
            "baseline_t": r.baseline_emissions_t, "heat_pump_t": r.heat_pump_emissions_t,
            "saved_t": r.co2_saved_t, "extra_cost": r.extra_cost_vs_baseline,
            "avoided_co2_tax": r.avoided_co2_tax,
        } for r in em.periods],
    }


def run(overrides: Dict[str, Any], size_loan_to_gap: bool = True) -> Dict[str, Any]:
    inputs = build_inputs(overrides)
    inputs, sized = _resolve(inputs, size_loan_to_gap)
    out = serialize(run_projection(inputs), inputs)
    if sized is not None and out.get("ok") and abs(out["summary"]["funding_gap"]) < ROUNDING_TOLERANCE_DKK:
        # The loan is rounded to whole DKK and financing fees depend on it,
        # so a gap of a few kroner either way is rounding, not a finding.
        out["warnings"] = [w for w in out["warnings"] if not w.startswith(("Funding gap of", "Funding surplus of"))]
    if out.get("ok"):
        out["deals"] = deals(overrides, size_loan_to_gap)
    out["options"] = {"size_loan_to_gap": size_loan_to_gap, "sized_loan": sized}
    out["model_version"] = model_version()
    return out


# ---------------------------------------------------------------------------
# Deal comparison: how the contract sets the baseline gas price
# ---------------------------------------------------------------------------
# Each deal is a full engine run on the current inputs with only these keys
# changed. The customer's real saving always uses the actual gas price; the
# deal only changes the price the provider's share is calculated on.
# ---------------------------------------------------------------------------
# Preset scenarios: created once in a fresh or existing database at start-up
# (see Database.seed_preset_scenario), owned by the first admin and shared.
# ---------------------------------------------------------------------------
PRESET_SCENARIOS: List[Dict[str, Any]] = [
    # ---- The 4 MW large case (the engine's own defaults) ----
    {
        "name": "4 MW large case (28 mDKK, grant 45%)",
        "folder": "4 MW",
        "description": (
            "A 4 MW heat pump: core CAPEX 28 mDKK, grant 45% of CAPEX received at the investment, loan "
            "sized to close the funding gap, equal-principal repayment. This is the model's own default "
            "(default_inputs.py, Excel workbook). Illustrative values."
        ),
        "overrides": dict(LARGE_CASE_OVERRIDES),
        "options": {"size_loan_to_gap": True},
    },
    # ---- Erhvervspuljen (BEK 213/2026): paid once, after completion --------
    {
        "name": "Small case",
        "folder": "Erhvervspuljen",
        "description": (
            "1.5 MW heat pump, CAPEX 11.5 mDKK (5.4 equipment + 6.1 installation); O&M 4.5% of CAPEX "
            "(2% maintenance + 2.5% repair reserve). Erhvervspuljen grant 40%, paid after completion "
            "(12 months) -- the cash dip before it arrives is the bridge financing needed. Sculpted "
            "repayment. Assumes the grant reaches the provider; under § 13, stk. 2 the applicant is "
            "likely the customer, so the contract must pass it on. Illustrative values."
        ),
        "overrides": dict(SMALL_CASE_OVERRIDES),
        "options": {"size_loan_to_gap": True},
    },
    {
        "name": "Small case, general rate 30%",
        "folder": "Erhvervspuljen",
        "description": (
            "The small case with the general Erhvervspuljen rate for a large enterprise (30%, § 11, stk. 1) "
            "instead of the conversion rate."
        ),
        "overrides": {**SMALL_CASE_OVERRIDES, "grant_rate": 0.30},
        "options": {"size_loan_to_gap": True},
    },
    {
        "name": "4 MW, Erhvervspuljen at the payback cap (40%)",
        "folder": "Erhvervspuljen",
        "description": (
            "The 4 MW large case funded by Erhvervspuljen. The 2-year payback floor (§ 10, stk. 5) caps "
            "the grant below the category rate, because the customer's yearly saving is large relative "
            "to CAPEX. Paid after completion (12 months). Equal-principal repayment."
        ),
        "overrides": {
            **LARGE_CASE_OVERRIDES,
            "grant_rate": ERH_CAP_RATE,
            "grant_expected": True,
            "grant_payment_delay_months": 12,
        },
        "options": {"size_loan_to_gap": True},
    },
    # ---- EU Innovation Fund, small-scale (CAPEX EUR 2.5-20M) ----------------
    {
        "name": "4 MW, Innovation Fund 60%",
        "folder": "Innovation Fund",
        "description": (
            "The 4 MW large case (28 mDKK, about EUR 3.8M: inside the EUR 2.5-20M small-scale band) with "
            "the maximum 60% of total CAPEX. 40% of the grant at the investment, the rest over the first "
            "3 operating years against verified GHG avoidance. Must first pass the innovation threshold."
        ),
        "overrides": {
            **LARGE_CASE_OVERRIDES,
            "grant_rate": 0.60,
            "grant_expected": True,
            "grant_payment_delay_months": 0,
            "grant_upfront_share": 0.40,
            "grant_balance_payment_years": 3,
        },
        "options": {"size_loan_to_gap": True},
    },
    {
        "name": "4 MW, Innovation Fund 40% requested",
        "folder": "Innovation Fund",
        "description": (
            "Same as the 60% case, requesting only 40% of CAPEX to score better on cost efficiency. "
            "Same payment profile (40% upfront, rest over 3 operating years)."
        ),
        "overrides": {
            **LARGE_CASE_OVERRIDES,
            "grant_rate": 0.40,
            "grant_expected": True,
            "grant_payment_delay_months": 0,
            "grant_upfront_share": 0.40,
            "grant_balance_payment_years": 3,
        },
        "options": {"size_loan_to_gap": True},
    },
    # ---- No grant -------------------------------------------------------------
    {
        "name": "4 MW, no grant",
        "folder": "No grant",
        "description": "The 4 MW large case with no grant at all; the loan covers the whole funding need.",
        "overrides": {**LARGE_CASE_OVERRIDES, "grant_rate": 0.0, "grant_expected": False},
        "options": {"size_loan_to_gap": True},
    },
]


DEALS: List[Dict[str, Any]] = [
    {"key": "locked", "name": "Locked price",
     "terms": "Gas price at signing (610 DKK/MWh) for the whole contract",
     "overrides": {"baseline_price_basis": "locked", "ets2_carbon_price": 0.0, "gas_price_path": "constant_rate"}},
    {"key": "carbon_pass_through", "name": "Carbon pass-through",
     "terms": "Fixed commodity part + CO2 tax / ETS2 as actually charged",
     "overrides": {"baseline_price_basis": "carbon_pass_through", "ets2_carbon_price": 0.0, "gas_price_path": "constant_rate"}},
    {"key": "carbon_pass_through_ets2", "name": "Carbon pass-through, if ETS2 comes (EUR 45/t)",
     "terms": "Same deal, with ETS2 at 336 DKK/t from the ETS2 start year",
     "overrides": {"baseline_price_basis": "carbon_pass_through", "ets2_carbon_price": 336.0, "gas_price_path": "constant_rate"}},
    {"key": "full_indexation", "name": "Full indexation (Energistyrelsen path)",
     "terms": "Actual market gas price each year -- The provider also takes commodity risk",
     "overrides": {"baseline_price_basis": "full_indexation", "ets2_carbon_price": 0.0, "gas_price_path": "ens_projection"}},
]


def deals(overrides: Dict[str, Any], size_loan_to_gap: bool = True) -> List[Dict[str, Any]]:
    rows = []
    for d in DEALS:
        inputs = build_inputs({**overrides, **d["overrides"]})
        inputs, _ = _resolve(inputs, size_loan_to_gap)
        r = run_projection(inputs)
        if r.errors:
            continue
        rows.append({
            "key": d["key"], "name": d["name"], "terms": d["terms"], "overrides": d["overrides"],
            "provider_revenue": sum(p.provider_service_revenue for p in r.periods),
            "customer_saving": sum((p.customer_net_saving or 0.0) for p in r.periods if p.contract_active),
            "npv_post_grant": _num(r.project_npv_post_grant),
            "irr_post_grant": _num(r.project_irr_post_grant.value),
            "min_dscr": _num(r.min_dscr),
        })
    base = next((x for x in rows if x["key"] == "locked"), None)
    for x in rows:
        x["extra_vs_locked"] = (x["provider_revenue"] - base["provider_revenue"]) if base else None
    return rows


# ---------------------------------------------------------------------------
# Scenario grids (bounded; every point is a full engine run)
# ---------------------------------------------------------------------------
def _apply_variable(inputs: InputSet, variable: str, value: float) -> InputSet:
    if variable == "capex_total":
        eq = inputs.require("capex_equipment")
        inst = inputs.require("capex_installation_integration")
        one = inputs.require("capex_one_time_project_costs")
        core = eq + inst
        share = eq / core if core > 0 else 0.45
        ov = {"capex_equipment": value * share, "capex_installation_integration": value * (1 - share)}
        # Keep the grant base tied to CAPEX when it currently equals the whole CAPEX.
        if abs(inputs.require("grant_eligible_cost") - (core + one)) < 1.0:
            ov["grant_eligible_cost"] = value + one
        return inputs.with_overrides(ov)
    if variable == "om_total_pct":
        core = inputs.require("capex_equipment") + inputs.require("capex_installation_integration")
        m = inputs.require("provider_paid_maintenance_cost")
        r = inputs.require("provider_paid_repair_reserve_cost")
        share = m / (m + r) if (m + r) > 0 else 0.4
        total = value * core
        return inputs.with_overrides({"provider_paid_maintenance_cost": total * share,
                                      "provider_paid_repair_reserve_cost": total * (1 - share)})
    return inputs.with_overrides({variable: _coerce(variable, value)})


def _point(inputs: InputSet) -> Dict[str, Any]:
    r = run_projection(inputs)
    if r.errors:
        return {"ok": False, "errors": r.errors}
    tail = [p for p in r.periods if p.period > 0]
    return {
        "ok": True,
        "loan": inputs.value("loan_amount"),
        "grant": r.funding.grant_receipt,
        "npv_post_grant": _num(r.project_npv_post_grant),
        "irr_post_grant": _num(r.project_irr_post_grant.value),
        "min_dscr": _num(r.min_dscr),
        "whole_period_dscr": _num(r.whole_period_dscr),
        "covenant_breach_periods": r.covenant_breach_periods,
        "min_cash": r.min_cash_balance,
        "cash_after_debt_service_total": sum(p.cfads - p.total_debt_service for p in tail),
        "dscr_by_period": [_dscr(p) for p in r.periods],
    }


def sensitivity(overrides: Dict[str, Any], variable: str, values: Iterable[float],
                size_loan_to_gap: bool = True) -> Dict[str, Any]:
    values = list(values)
    if not values or len(values) > MAX_GRID_POINTS:
        raise ValidationError({"values": f"give between 1 and {MAX_GRID_POINTS} values"})
    if variable not in VIRTUAL_VARIABLES:
        spec = SPECS.get(variable)
        if spec is None or not spec.editable or spec.kind not in ("number", "int"):
            raise ValidationError({"variable": "not a numeric, editable input"})
    else:
        for v in values:
            if not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0 or v > (1e9 if variable == "capex_total" else 0.5):
                raise ValidationError({"values": "out of range"})
    base = build_inputs(overrides)
    points = []
    for v in values:
        try:
            inp = _apply_variable(base, variable, v)
        except ValueError as e:
            raise ValidationError({"values": f"{v}: {e}"})
        inp, _ = _resolve(inp, size_loan_to_gap)
        points.append({"value": v, **_point(inp)})
    return {"variable": variable, "size_loan_to_gap": size_loan_to_gap, "points": points,
            "model_version": model_version()}


def grant_scenarios(overrides: Dict[str, Any], rates: Iterable[float]) -> Dict[str, Any]:
    rates = list(rates)
    if not rates or len(rates) > 11:
        raise ValidationError({"rates": "give between 1 and 11 grant rates"})
    base = build_inputs(overrides)
    rows = []
    for rate in rates:
        rate_v = _coerce("grant_rate", rate)
        row: Dict[str, Any] = {"grant_rate": rate_v}
        for method in ("equal_principal", "sculpted"):
            inp = base.with_overrides({"grant_rate": rate_v, "grant_expected": 1,
                                       "loan_repayment_method": method})
            inp, _ = _resolve(inp, True)
            row[method] = _point(inp)
        rows.append(row)
    return {"rows": rows, "model_version": model_version()}


# ---------------------------------------------------------------------------
# No-grant financing grid
# ---------------------------------------------------------------------------
NO_GRANT_MAX_COMBOS = 96


def _int_list(name: str, raw: Iterable[Any], lo: int, hi: int) -> List[int]:
    vals = []
    for v in raw:
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or abs(v - round(v)) > 1e-9:
            raise ValidationError({name: "whole numbers only"})
        v = int(round(v))
        if not lo <= v <= hi:
            raise ValidationError({name: f"between {lo} and {hi}"})
        vals.append(v)
    if not vals:
        raise ValidationError({name: "give at least one value"})
    return sorted(set(vals))


def no_grant_grid(overrides: Dict[str, Any], contract_years: Iterable[Any], tenor_years: Iterable[Any],
                  tier1_years: Iterable[Any], tier2_shares: Iterable[Any]) -> Dict[str, Any]:
    """Financing without any grant: for every combination of contract length,
    loan tenor, years at the tier-1 share and the tier-2 share, report

      * the project's own returns (investor test),
      * whether a loan sized to the whole funding need passes the bank test
        with equal-principal repayment, and
      * the debt capacity: the largest sculpted loan that meets the sizing
        target every year, and what that leaves to be funded otherwise.

    Loan tenors longer than the contract are skipped: the debt would have
    to be repaid after the savings stop. The analysis horizon is set to the
    contract length plus the commissioning period.
    """
    contracts = _int_list("contract_years", contract_years, 1, 30)
    tenors = _int_list("tenor_years", tenor_years, 1, 30)
    tier1 = _int_list("tier1_years", tier1_years, 0, 30)
    shares = sorted({_coerce("savings_share_tier2", s) for s in tier2_shares})
    if not shares:
        raise ValidationError({"tier2_shares": "give at least one value"})
    combos = [(c, l, t, s) for c in contracts for l in tenors for t in tier1 for s in shares if l <= c and t <= c]
    if not combos:
        raise ValidationError({"tenor_years": "no combination has tenor ≤ contract and tier-1 years ≤ contract"})
    if len(combos) > NO_GRANT_MAX_COMBOS:
        raise ValidationError({"grid": f"{len(combos)} combinations; keep it to {NO_GRANT_MAX_COMBOS} or fewer"})

    base = build_inputs(overrides)
    delay_years = math.ceil(base.require("commissioning_delay_months") / 12) if base.require("commissioning_delay_months") > 0 else 0
    target = base.require("sculpting_target_dscr")
    covenant = base.require("dscr_covenant")
    hurdle = real_discount_rate(base)

    rows = []
    for c, l, t, s in combos:
        common = {"grant_rate": 0.0, "contract_duration_years": c, "loan_tenor_years": l,
                  "savings_share_tier1_years": t, "savings_share_tier2": s,
                  "analysis_horizon_years": c + delay_years, "loan_grace_period_years": 0,
                  "loan_balloon_payment": 0.0}
        full, _ = _resolve(base.with_overrides({**common, "loan_repayment_method": "equal_principal"}), True)
        full_pt = _point(full)
        cap = max_loan_at_dscr(base.with_overrides({**common, "loan_repayment_method": "sculpted"}), target)
        irr = full_pt.get("irr_post_grant")
        investor = irr is not None and irr >= hurdle and (full_pt.get("npv_post_grant") or 0) > 0
        need_total = cap.funding_requirement_at_max_loan
        rows.append({
            "contract_years": c, "tenor_years": l, "tier1_years": t, "tier2_share": s,
            "irr": irr, "npv": full_pt.get("npv_post_grant"), "investor_test": investor,
            "full_loan": full_pt.get("loan"), "full_loan_min_dscr": full_pt.get("min_dscr"),
            "full_loan_bank_test": full_pt.get("ok", False) and not full_pt.get("covenant_breach_periods"),
            "max_loan": cap.max_loan, "remaining_need": cap.remaining_funding_need,
            "funding_requirement": need_total,
            "debt_share": (cap.max_loan / need_total) if need_total else None,
            "covers_full_need": cap.covers_full_need,
            "overrides": {**common},
        })
    return {"rows": rows, "sculpting_target": target, "covenant": covenant, "hurdle": hurdle,
            "delay_years": delay_years, "skipped_longer_tenor": sum(1 for c in contracts for l in tenors if l > c),
            "model_version": model_version()}


# ---------------------------------------------------------------------------
# Grant programmes x heat-pump size (added 2026-10-02)
# ---------------------------------------------------------------------------
EUR_DKK = 7.46
# Illustrative CAPEX by size (MW thermal -> mDKK, equipment + installation).
DEFAULT_CAPEX_CURVE: List[Tuple[float, float]] = [(0.5, 5.5), (1.0, 8.5), (1.5, 11.5), (2.0, 14.0), (4.0, 28.0), (6.0, 39.0)]
DEFAULT_SIZES_MW: List[float] = [0.5, 1.0, 1.5, 2.0, 3.0, 4.0, 5.0, 6.0]
GRANT_GRID_MAX_CELLS = 96

GRANT_PROGRAMS: Dict[str, Dict[str, Any]] = {
    "erhvervspuljen": {
        "name": "Erhvervspuljen (Energistyrelsen)",
        "source": "BEK nr. 213 af 23/01/2026",
        "categories": {
            "conversion": {"label": "Conversion from fossil fuel (§ 11, stk. 2)",
                           "rates": {"small": 0.60, "medium": 0.50, "large": 0.40}},
            "heat_pump": {"label": "Heat pump, air/ground/water source, SCOP >= 2.3 (§ 11, stk. 4)",
                          "rates": {"small": 0.60, "medium": 0.55, "large": 0.45}},
            "general": {"label": "General energy efficiency (§ 11, stk. 1)",
                        "rates": {"small": 0.50, "medium": 0.40, "large": 0.30}},
        },
        "default_rates": [0.30, 0.40, 0.45, 0.50, 0.55, 0.60],
        "payment": "One payment after completion (§ 30): modelled as received 6 months after the commissioning period ends.",
        "notes": [
            "Grant capped so the customer's payback stays at least 2 years (§ 10, stk. 5); "
            "approximated as eligible cost − 2 × the customer's first-year energy saving at the model's prices.",
            "No grant below 50,000 DKK (§ 10, stk. 6).",
            "Only savings in the applicant's own energy use count (§ 13, stk. 2): the applicant is likely the "
            "customer, so the contract must pass the grant on to the provider. The model assumes it does.",
        ],
    },
    "innovation_fund": {
        "name": "EU Innovation Fund, small-scale projects",
        "source": "IF25 NZT call fiche; Delegated Regulation 2019/856 Art. 5",
        "categories": {"small_scale": {"label": "Small-scale projects (CAPEX EUR 2.5-20M)",
                                       "rates": {"small": 0.60, "medium": 0.60, "large": 0.60}}},
        "default_rates": [0.30, 0.40, 0.50, 0.60],
        "capex_band_eur": [2_500_000.0, 20_000_000.0],
        "upfront_share": 0.40,
        "balance_years": 3,
        "payment": "Up to 40% against milestones until financial close (modelled at the investment), "
                   "the rest over the first 3 operating years against verified GHG avoidance.",
        "notes": [
            "Relevant costs for small-scale projects = total CAPEX; maximum 60%. Applicants may request less "
            "to score better on cost efficiency.",
            "Eligible only for CAPEX between EUR 2.5M and 20M (about 18.7-149 mDKK).",
            "Degree of innovation is scored first (threshold 9/15); a standard heat-pump install may fail it.",
            "Full amount only if at least 75% of the planned GHG avoidance is reached; financial capacity is "
            "checked above EUR 60,000 (no trading history is a rejection risk).",
        ],
    },
    "none": {
        "name": "No grant",
        "source": "",
        "categories": {"none": {"label": "No grant", "rates": {"small": 0.0, "medium": 0.0, "large": 0.0}}},
        "default_rates": [0.0],
        "payment": "",
        "notes": [],
    },
}


def capex_for_size(mw: float, curve: List[Tuple[float, float]]) -> float:
    """Core CAPEX (DKK) for a size, piecewise-linear through the curve and
    extrapolated with the nearest segment's slope (never below 0)."""
    pts = sorted(curve)
    if len(pts) == 1:
        return pts[0][1] * 1e6 * mw / pts[0][0]
    if mw <= pts[0][0]:
        (x0, y0), (x1, y1) = pts[0], pts[1]
    elif mw >= pts[-1][0]:
        (x0, y0), (x1, y1) = pts[-2], pts[-1]
    else:
        i = next(k for k in range(1, len(pts)) if mw <= pts[k][0])
        (x0, y0), (x1, y1) = pts[i - 1], pts[i]
    y = y0 + (y1 - y0) * (mw - x0) / (x1 - x0) if x1 != x0 else y0
    return max(0.0, y) * 1e6


def _size_overrides(base: InputSet, mw: float, core: float) -> Dict[str, Any]:
    eq = base.require("capex_equipment"); inst = base.require("capex_installation_integration")
    one = base.require("capex_one_time_project_costs")
    cur_core = eq + inst
    eq_share = eq / cur_core if cur_core > 0 else 0.45
    m = base.require("provider_paid_maintenance_cost"); rr = base.require("provider_paid_repair_reserve_cost")
    m_pct = m / cur_core if cur_core > 0 else 0.02
    r_pct = rr / cur_core if cur_core > 0 else 0.03
    ov = {"thermal_capacity_kw": mw * 1000.0,
          "capex_equipment": core * eq_share, "capex_installation_integration": core * (1 - eq_share),
          "provider_paid_maintenance_cost": core * m_pct, "provider_paid_repair_reserve_cost": core * r_pct}
    # keep the grant base tied to CAPEX when it currently equals the whole CAPEX
    tied = abs(base.require("grant_eligible_cost") - (cur_core + one)) < 1.0
    ov["grant_eligible_cost"] = core + one if tied else base.require("grant_eligible_cost") * core / cur_core
    return ov


def _float_list(name: str, raw: Iterable[Any], lo: float, hi: float, limit: int) -> List[float]:
    vals = []
    for v in raw:
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not lo <= v <= hi:
            raise ValidationError({name: f"numbers between {lo:g} and {hi:g}"})
        vals.append(float(v))
    vals = sorted(set(vals))
    if not vals:
        raise ValidationError({name: "give at least one value"})
    if len(vals) > limit:
        raise ValidationError({name: f"at most {limit} values"})
    return vals


def grant_size_grid(overrides: Dict[str, Any], program: str, rates: Iterable[Any], sizes_mw: Iterable[Any],
                    capex_curve: Optional[Iterable[Iterable[Any]]] = None) -> Dict[str, Any]:
    """For one grant programme: every grant rate x heat-pump size, with the
    programme's payment timing, caps and eligibility, both repayment methods,
    the loan sized to close the funding gap. Each cell is a full engine run."""
    prog = GRANT_PROGRAMS.get(program)
    if prog is None:
        raise ValidationError({"program": "unknown grant programme"})
    rates = _float_list("rates", rates, 0.0, 1.0, 11) if program != "none" else [0.0]
    sizes = _float_list("sizes_mw", sizes_mw, 0.05, 50.0, 12)
    curve: List[Tuple[float, float]] = []
    for pt in (capex_curve or DEFAULT_CAPEX_CURVE):
        pt = list(pt)
        if len(pt) != 2 or any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or x <= 0 for x in pt):
            raise ValidationError({"capex_curve": "pairs of positive numbers: MW and mDKK"})
        curve.append((float(pt[0]), float(pt[1])))
    if not curve or len({x for x, _ in curve}) != len(curve):
        raise ValidationError({"capex_curve": "give each size once"})
    if len(rates) * len(sizes) > GRANT_GRID_MAX_CELLS:
        raise ValidationError({"grid": f"{len(rates) * len(sizes)} cells; keep it to {GRANT_GRID_MAX_CELLS} or fewer"})

    base = build_inputs(overrides)
    hurdle = real_discount_rate(base)
    covenant = base.require("dscr_covenant")
    target = base.require("sculpting_target_dscr")
    delay_m = int(base.require("commissioning_delay_months"))
    one = base.require("capex_one_time_project_costs")

    if program == "erhvervspuljen":
        timing = {"grant_payment_delay_months": delay_m + 6, "grant_upfront_share": None}
    elif program == "innovation_fund":
        timing = {"grant_payment_delay_months": 0, "grant_upfront_share": prog["upfront_share"],
                  "grant_balance_payment_years": prog["balance_years"]}
    else:
        timing = {}

    size_rows, cells = [], []
    for mw in sizes:
        core = capex_for_size(mw, curve)
        sov = _size_overrides(base, mw, core)
        sized = base.with_overrides(sov)
        eligible_cost = sized.require("grant_eligible_cost")
        total_capex = core + one
        info: Dict[str, Any] = {"mw": mw, "capex": core, "eligible_cost": eligible_cost, "eligible": True,
                                "max_rate": None, "note": ""}
        if program == "innovation_fund":
            lo, hi = prog["capex_band_eur"]
            eur = total_capex / EUR_DKK
            info["eligible"] = lo <= eur <= hi
            if not info["eligible"]:
                info["note"] = f"CAPEX EUR {eur / 1e6:.1f}M is outside the EUR 2.5-20M band"
        if program == "erhvervspuljen":
            nog = run_projection(sized.with_overrides({"grant_expected": 0, "grant_rate": 0.0}))
            first = next((p for p in nog.periods if p.contract_active), None)
            saving = first.savings_before_fee if first and first.savings_before_fee else 0.0
            cap = max(0.0, eligible_cost - 2.0 * saving)
            info["max_rate"] = cap / eligible_cost if eligible_cost > 0 else 0.0
            info["first_year_saving"] = saving
            info["note"] = f"2-year payback floor caps the grant at {info['max_rate']:.0%}"
        size_rows.append(info)

        for rate in rates:
            cell: Dict[str, Any] = {"mw": mw, "rate": rate, "capex": core}
            if not info["eligible"]:
                cell.update({"verdict": "not_eligible"}); cells.append(cell); continue
            eff = rate if info["max_rate"] is None else min(rate, info["max_rate"])
            grant_amt = eff * eligible_cost
            if program == "erhvervspuljen" and 0 < grant_amt < 50_000:
                eff, grant_amt = 0.0, 0.0
            ov_case = {**sov, **timing, "grant_rate": eff, "grant_expected": 1 if eff > 0 else 0}
            res = {}
            for method in ("equal_principal", "sculpted"):
                inp, _ = _resolve(base.with_overrides({**ov_case, "loan_repayment_method": method}), True)
                res[method] = _point(inp)
            ep, sc = res["equal_principal"], res["sculpted"]
            if not ep.get("ok"):
                cell.update({"verdict": "error", "errors": ep.get("errors")}); cells.append(cell); continue
            irr, npv_ = ep["irr_post_grant"], ep["npv_post_grant"]
            investor = irr is not None and irr >= hurdle and (npv_ or 0) > 0
            bank_ep = ep["min_dscr"] is not None and ep["min_dscr"] >= covenant - 1e-9 and not ep["covenant_breach_periods"]
            bank_sc = sc.get("ok") and sc["min_dscr"] is not None and sc["min_dscr"] >= covenant - 1e-9 and not sc["covenant_breach_periods"]
            verdict = ("fail_investor" if not investor else "pass" if bank_ep else "pass_sculpted" if bank_sc else "fail_bank")
            cell.update({
                "effective_rate": eff, "capped": eff < rate - 1e-9, "grant": grant_amt,
                "irr": irr, "npv": npv_, "loan": ep["loan"],
                "min_dscr_equal": ep["min_dscr"], "min_dscr_sculpted": sc.get("min_dscr"),
                "bridge": min(0.0, sc.get("min_cash") or 0.0) if verdict == "pass_sculpted" else min(0.0, ep["min_cash"] or 0.0),
                "investor_test": investor, "bank_equal": bank_ep, "bank_sculpted": bool(bank_sc), "verdict": verdict,
                "overrides": {**ov_case, "loan_repayment_method": "equal_principal" if bank_ep or not bank_sc else "sculpted"},
            })
            cells.append(cell)
    return {"program": program, "program_name": prog["name"], "source": prog["source"], "payment": prog["payment"],
            "notes": prog["notes"], "rates": rates, "sizes": size_rows, "cells": cells,
            "capex_curve": sorted(curve), "hurdle": hurdle, "covenant": covenant, "sculpting_target": target,
            "model_version": model_version()}


def grant_programs() -> Dict[str, Any]:
    return {"programs": {k: {kk: v[kk] for kk in ("name", "source", "categories", "default_rates", "payment", "notes")}
                         for k, v in GRANT_PROGRAMS.items()},
            "default_sizes_mw": DEFAULT_SIZES_MW, "default_capex_curve": DEFAULT_CAPEX_CURVE}


# ---------------------------------------------------------------------------
# Investment case: debt capacity, break-even, tornado
# ---------------------------------------------------------------------------
def _run_inputs(overrides: Dict[str, Any], size_loan_to_gap: bool) -> InputSet:
    inputs, _ = _resolve(build_inputs(overrides), size_loan_to_gap)
    return inputs


def debt_capacity(overrides: Dict[str, Any], size_loan_to_gap: bool = True) -> Dict[str, Any]:
    """Largest loan the cash flow carries at the DSCR covenant, for both
    repayment methods (sculpted with its target set to the covenant), next
    to the loan in the current run."""
    inputs = _run_inputs(overrides, size_loan_to_gap)
    cov = inputs.require("dscr_covenant")
    rows = []
    for method, extra in (("equal_principal", {}), ("sculpted", {"sculpting_target_dscr": cov})):
        cap = ic.debt_capacity(inputs.with_overrides({"loan_repayment_method": method, **extra}), cov)
        rows.append({
            "method": method, "max_loan": cap.max_loan, "current_loan": cap.current_loan,
            "headroom": cap.headroom, "min_dscr_at_max": _num(cap.resulting_min_dscr),
            "capped": cap.capped_at_search_limit,
        })
    req = run_projection(inputs).funding
    return {"covenant": cov, "current_method": inputs.value("loan_repayment_method"),
            "funding_requirement": req.funding_requirement if req else None,
            "grant": req.grant_receipt if req else None, "equity": req.equity if req else None,
            "rows": rows, "model_version": model_version()}


def _current_variable(inputs: InputSet, variable: str) -> float:
    if variable == "capex_total":
        return inputs.require("capex_equipment") + inputs.require("capex_installation_integration")
    if variable == "om_total_pct":
        core = inputs.require("capex_equipment") + inputs.require("capex_installation_integration")
        return (inputs.require("provider_paid_maintenance_cost")
                + inputs.require("provider_paid_repair_reserve_cost")) / core if core else 0.0
    return float(inputs.require(variable))


def _within_spec(variable: str, x: float) -> float:
    """Clamp a probe value to the input's allowed range (virtual variables:
    non-negative)."""
    spec = SPECS.get(variable)
    lo = spec.min if (spec and spec.min is not None) else 0.0
    hi = spec.max if (spec and spec.max is not None) else float("inf")
    return min(max(x, lo), hi)


def _metrics_at(base: InputSet, variable: str, value: float, size_loan_to_gap: bool) -> Dict[str, Any]:
    try:
        inp = _apply_variable(base, variable, value)
    except ValueError:
        return {"npv": None, "min_dscr": None, "irr": None}
    inp, _ = _resolve(inp, size_loan_to_gap)
    r = run_projection(inp)
    if r.errors:
        return {"npv": None, "min_dscr": None, "irr": None}
    dscr = r.min_dscr if r.min_dscr is not None else float("inf")  # no debt service left = passes
    return {"npv": r.project_npv_post_grant, "min_dscr": dscr, "irr": r.project_irr_post_grant.value}


# key, label, unit/display, bound on the side that hurts, bound on the side that helps
BREAK_EVEN_VARIABLES: List[Tuple[str, str, str, Any, Any]] = [
    ("system_cop", "Heat pump COP", "x", lambda cur, inp: 1.0, lambda cur, inp: 8.0),
    ("electricity_price", "Electricity price", "DKK/MWh", lambda cur, inp: cur * 6.0, lambda cur, inp: 0.0),
    ("baseline_fuel_price", "Gas price (2025, all-in)", "DKK/MWh",
     lambda cur, inp: float(inp.require("co2_tax_net_2025")) + 1.0, lambda cur, inp: cur * 5.0),
    ("capex_total", "Core CAPEX (equipment + installation)", "DKK", lambda cur, inp: cur * 4.0, lambda cur, inp: cur * 0.1),
    ("equivalent_full_load_hours", "Full-load hours", "h/yr", lambda cur, inp: 100.0, lambda cur, inp: 8760.0),
    ("savings_share_tier2", "Provider share, tier 2", "pct", lambda cur, inp: 0.0, lambda cur, inp: 1.0),
    ("om_total_pct", "O&M as % of core CAPEX", "pct", lambda cur, inp: 0.4, lambda cur, inp: 0.0),
    ("loan_interest_rate", "Loan interest rate", "pct", lambda cur, inp: 0.5, lambda cur, inp: 0.0),
]


def break_even(overrides: Dict[str, Any], size_loan_to_gap: bool = True) -> Dict[str, Any]:
    """For each key input: the value at which post-grant NPV reaches 0
    (equivalently IRR = discount rate) and the value at which the weakest
    year's DSCR reaches the covenant, everything else as in the current
    run. Each probe is a full engine run (loan re-sized when the toggle is
    on)."""
    base = build_inputs(overrides)
    ref = _run_inputs(overrides, size_loan_to_gap)
    cov = ref.require("dscr_covenant")
    rows = []
    for key, label, unit, bad, good in BREAK_EVEN_VARIABLES:
        cur = _current_variable(base, key)
        cache: Dict[float, Dict[str, Any]] = {}

        def at(x: float) -> Dict[str, Any]:
            if x not in cache:
                cache[x] = _metrics_at(base, key, x, size_loan_to_gap)
            return cache[x]

        now = at(cur)
        row: Dict[str, Any] = {"key": key, "label": label, "unit": unit, "current": cur,
                               "npv_now": _num(now["npv"]), "min_dscr_now": _num(now["min_dscr"])}
        for metric, target in (("npv", 0.0), ("min_dscr", cov)):
            v_now = now[metric]
            passing = v_now is not None and v_now >= target
            other = _within_spec(key, bad(cur, base) if passing else good(cur, base))
            be = ic.break_even(lambda x, m=metric: at(x)[m], target, cur, other, rel_tol=1e-3, max_iter=40)
            lo_v, hi_v = be.metric_at_lo, be.metric_at_hi
            no_effect = (lo_v is not None and hi_v is not None and math.isfinite(lo_v) and math.isfinite(hi_v)
                         and abs(lo_v - hi_v) <= 1e-6 * max(1.0, abs(lo_v)))
            status = "no_effect" if (be.status != "found" and no_effect) else be.status
            change = None
            if be.value is not None and cur:
                change = (be.value - cur) / abs(cur)
            row[metric] = {"value": _num(be.value), "status": status, "passing_now": passing,
                           "change": _num(change), "searched_to": other}
        rows.append(row)
    return {"covenant": cov, "discount_rate": real_discount_rate(ref),
            "size_loan_to_gap": size_loan_to_gap, "rows": rows, "model_version": model_version()}


TORNADO_VARIABLES: List[Tuple[str, str, str]] = [
    ("capex_total", "Core CAPEX", "DKK"),
    ("system_cop", "Heat pump COP", "x"),
    ("electricity_price", "Electricity price", "DKK/MWh"),
    ("baseline_fuel_price", "Gas price (2025, all-in)", "DKK/MWh"),
    ("equivalent_full_load_hours", "Full-load hours", "h/yr"),
    ("savings_share_tier1", "Provider share, tier 1", "pct"),
    ("savings_share_tier2", "Provider share, tier 2", "pct"),
    ("om_total_pct", "O&M as % of core CAPEX", "pct"),
    ("contingency_rate", "Contingency rate", "pct"),
    ("loan_interest_rate", "Loan interest rate", "pct"),
    ("discount_rate_project", "Discount rate", "pct"),
]
TORNADO_METRICS = ("npv", "min_dscr", "irr")


def tornado(overrides: Dict[str, Any], swing: float = 0.15, metric: str = "npv",
            size_loan_to_gap: bool = True) -> Dict[str, Any]:
    """Every key input moved down and up by the same relative ``swing``
    (chosen by the user, e.g. 15%), everything else held; bars ranked by
    how much the chosen metric moves."""
    if metric not in TORNADO_METRICS:
        raise ValidationError({"metric": "one of " + ", ".join(TORNADO_METRICS)})
    if not (isinstance(swing, (int, float)) and math.isfinite(swing) and 0.01 <= swing <= 0.5):
        raise ValidationError({"swing": "between 1% and 50%"})
    base = build_inputs(overrides)
    ref = _metrics_at(base, "system_cop", float(base.require("system_cop")), size_loan_to_gap)
    labels = {k: (lab, unit) for k, lab, unit in TORNADO_VARIABLES}

    def clamp(key: str, x: float) -> float:
        return _within_spec(key, x)

    def evaluate(key: str, x: float) -> Optional[float]:
        v = _metrics_at(base, key, x, size_loan_to_gap)[metric]
        return None if (v is None or not math.isfinite(v)) else v

    variables = []
    for key, _, _ in TORNADO_VARIABLES:
        cur = _current_variable(base, key)
        variables.append((key, clamp(key, cur * (1 - swing)), clamp(key, cur * (1 + swing))))
    bars = ic.tornado(evaluate, variables)
    base_v = ref[metric]
    return {
        "metric": metric, "swing": swing,
        "base": None if (base_v is None or not math.isfinite(base_v)) else base_v,
        "covenant": base.require("dscr_covenant"), "discount_rate": real_discount_rate(base),
        "bars": [{"key": b.key, "label": labels[b.key][0], "unit": labels[b.key][1],
                  "current": _current_variable(base, b.key),
                  "low_input": b.low_input, "high_input": b.high_input,
                  "at_low": _num(b.metric_at_low), "at_high": _num(b.metric_at_high), "swing": b.swing}
                 for b in bars],
        "model_version": model_version(),
    }


# ---------------------------------------------------------------------------
# Monte Carlo (heatpump_model.monte_carlo does the work; this only validates)
# ---------------------------------------------------------------------------
MC_MIN_RUNS, MC_MAX_RUNS = 100, 20_000
MC_INPUT_FOR = {"electricity_price": "electricity_price", "gas_price": "baseline_fuel_price",
                "capex": "capex_equipment", "cop": "system_cop",
                "useful_heat": "equivalent_full_load_hours", "grant": "grant_rate",
                "opex": "opex_uncertainty_factor", "interest_rate": "loan_interest_rate",
                "inflation": "inflation_rate"}
MC_BOUNDS = {"electricity_price": (0.0, 10_000.0), "gas_price": (0.0, 10_000.0), "capex": (0.0, 1e9),
             "cop": (1.0, 8.0), "useful_heat": (0.0, 8760.0), "grant": (0.0, 1.0),
             "opex": (0.0, 5.0), "interest_rate": (0.0, 0.5), "inflation": (-0.05, 0.2)}


def monte_carlo_defaults(overrides: Dict[str, Any]) -> Dict[str, Any]:
    """Starting variable list for the Monte Carlo tab: ranges only where an
    Input carries its own low/high, everything else switched off."""
    from heatpump_model import monte_carlo as mc
    inputs = build_inputs(overrides)
    return {
        "variables": [{**asdict(s), "current": mc.current_value(inputs, s.key)} for s in mc.default_specs(inputs)],
        "distributions": list(mc.DISTRIBUTIONS),
        "not_implemented": mc.SPEC_NOT_IMPLEMENTED,
        "limits": {"min_runs": MC_MIN_RUNS, "max_runs": MC_MAX_RUNS},
        "model_version": model_version(),
    }


def monte_carlo_specs(inputs: InputSet, raw: Optional[List[Dict[str, Any]]]):
    """Validate the user's variable list against the defaults. Unknown keys
    are rejected; a variable can only be on with a valid low < high range."""
    from heatpump_model import monte_carlo as mc
    defaults = {s.key: s for s in mc.default_specs(inputs)}
    if raw is None:
        return list(defaults.values())
    errors: Dict[str, str] = {}
    given: Dict[str, Dict[str, Any]] = {}
    for item in raw:
        key = str(item.get("key", ""))
        if key not in defaults:
            errors[key or "?"] = "Unknown Monte Carlo variable." if key not in mc.SPEC_NOT_IMPLEMENTED \
                else mc.SPEC_NOT_IMPLEMENTED[key]
            continue
        given[key] = item
    specs = []
    for key, d in defaults.items():
        item = given.get(key)
        if item is None:
            specs.append(d)
            continue
        enabled = bool(item.get("enabled"))
        vals: Dict[str, Optional[float]] = {}
        for f in ("low", "high", "mode"):
            v = item.get(f)
            if v in (None, ""):
                vals[f] = None
                continue
            try:
                x = float(v)
            except (TypeError, ValueError):
                errors[f"{key}.{f}"] = "Must be a number."
                continue
            lo, hi = MC_BOUNDS[key]
            if not math.isfinite(x) or x < lo or x > hi:
                errors[f"{key}.{f}"] = f"Must be between {lo:g} and {hi:g}."
                continue
            vals[f] = x
        low, high = vals.get("low"), vals.get("high")
        if enabled and (low is None or high is None):
            errors[key] = "Switched on but the range is blank. Fill low and high, or switch it off."
        elif enabled and not high > low:
            errors[key] = "High must be above low."
        mode = vals.get("mode") if vals.get("mode") is not None else d.mode
        if enabled and d.distribution == "triangular" and low is not None and high is not None and mode is not None \
                and not (low <= mode <= high):
            errors[f"{key}.mode"] = "The most likely value must lie between low and high."
        src = str(item.get("source") or "")[:80] or ("user range" if enabled else d.source)
        specs.append(mc.VariableSpec(key=key, label=d.label, distribution=d.distribution, low=low, high=high,
                                     mode=mode, enabled=enabled, unit=d.unit, source=src))
    if errors:
        raise ValidationError(errors)
    return specs


def monte_carlo_request(overrides: Dict[str, Any], variables: Optional[List[Dict[str, Any]]], n_runs: int,
                        seed: Optional[int], size_loan_to_gap: bool, price_correlation: float = 0.6) -> Dict[str, Any]:
    """Validate a request and return what the job needs plus its cache key."""
    from heatpump_model import monte_carlo as mc
    errors: Dict[str, str] = {}
    try:
        n = int(n_runs)
        if not MC_MIN_RUNS <= n <= MC_MAX_RUNS:
            errors["n_runs"] = f"Must be between {MC_MIN_RUNS:,} and {MC_MAX_RUNS:,}."
    except (TypeError, ValueError):
        errors["n_runs"] = "Must be a whole number."
        n = 0
    if seed is not None and not (0 <= int(seed) < 2 ** 32):
        errors["seed"] = "Must be between 0 and 4,294,967,295."
    try:
        rho = float(price_correlation or 0.0)
        if not -0.99 <= rho <= 0.99:
            errors["price_correlation"] = "Must be between -0.99 and 0.99."
    except (TypeError, ValueError):
        errors["price_correlation"] = "Must be a number."
        rho = 0.0
    if errors:
        raise ValidationError(errors)
    inputs = build_inputs(overrides)
    specs = monte_carlo_specs(inputs, variables)
    if not any(s.is_usable() for s in specs):
        raise ValidationError({"variables": "Switch on at least one variable with a range."})
    if seed is None:  # record a seed anyway, so every run can be reproduced
        seed = secrets.randbelow(2 ** 32)
    payload = {"overrides": overrides, "specs": [asdict(s) for s in specs], "n_runs": n,
               "seed": int(seed), "size_loan_to_gap": bool(size_loan_to_gap), "model": model_version()}
    if rho:
        payload["price_correlation"] = rho  # left out at 0 so earlier cached runs still match
    key = mc.cache_key(payload)
    return {"inputs": inputs, "specs": specs, "n_runs": n, "seed": int(seed),
            "size_loan_to_gap": bool(size_loan_to_gap), "cache_key": key, "price_correlation": rho}


def monte_carlo_run(req: Dict[str, Any], workers: int = 1, progress=None) -> Dict[str, Any]:
    from heatpump_model import monte_carlo as mc
    try:
        res = mc.run_monte_carlo(req["inputs"], n_runs=req["n_runs"], seed=req["seed"], specs=req["specs"],
                                 size_loan_to_gap=req["size_loan_to_gap"], workers=workers, progress=progress,
                                 price_correlation=req.get("price_correlation", 0.0))
    except (OSError, RuntimeError):  # a process pool can fail on some hosts: fall back to one process
        if workers <= 1:
            raise
        res = mc.run_monte_carlo(req["inputs"], n_runs=req["n_runs"], seed=req["seed"], specs=req["specs"],
                                 size_loan_to_gap=req["size_loan_to_gap"], workers=1, progress=progress,
                                 price_correlation=req.get("price_correlation", 0.0))
    out = res.to_dict(include_runs=False)
    out["summary"] = json_safe(out["summary"])
    out["model_version"] = model_version()
    return out


def json_safe(x: Any) -> Any:
    if isinstance(x, dict):
        return {k: json_safe(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [json_safe(v) for v in x]
    return _num(x)


# ---------------------------------------------------------------------------
# Grant check for one project (added 2026-10-09)
# ---------------------------------------------------------------------------
ENTERPRISE_SIZES = ("small", "medium", "large")
ERHVERVSPULJEN_MIN_GRANT = 50_000.0


def grant_check(overrides: Dict[str, Any], enterprise: str = "large", category: str = "heat_pump") -> Dict[str, Any]:
    """Which programme fits the project in the current inputs, and for how much.
    Uses the same programme rules as the Grants x size grid; nothing new is
    assumed here. The Erhvervspuljen payback floor is shown under both readings
    of 'saving' (the whole project's saving vs the customer's own net saving)."""
    if enterprise not in ENTERPRISE_SIZES:
        raise ValidationError({"enterprise": "small, medium or large"})
    cats = GRANT_PROGRAMS["erhvervspuljen"]["categories"]
    if category not in cats:
        raise ValidationError({"category": "unknown Erhvervspuljen category"})
    inputs = build_inputs(overrides)
    eligible = inputs.require("grant_eligible_cost")
    core = inputs.require("capex_equipment") + inputs.require("capex_installation_integration")
    total_capex = core + inputs.require("capex_one_time_project_costs")
    nog = run_projection(inputs.with_overrides({"grant_expected": 0, "grant_rate": 0.0}))
    if nog.errors:
        return {"ok": False, "errors": nog.errors}
    first = next((p for p in nog.periods if p.contract_active), None)
    total_saving = (first.savings_before_fee or 0.0) if first else 0.0
    customer_saving = (first.customer_net_saving or 0.0) if first else 0.0
    delay_m = int(inputs.require("commissioning_delay_months"))
    mw = inputs.require("thermal_capacity_kw") / 1000.0

    programmes: List[Dict[str, Any]] = []
    # ---- Erhvervspuljen ----
    ep = GRANT_PROGRAMS["erhvervspuljen"]
    rate = cats[category]["rates"][enterprise]
    requested = rate * eligible

    def capped(saving: float) -> Dict[str, Any]:
        cap = max(0.0, eligible - 2.0 * saving)
        g = min(requested, cap)
        too_small = 0 < g < ERHVERVSPULJEN_MIN_GRANT
        return {"saving_counted": saving, "cap": cap, "grant": 0.0 if too_small else g,
                "effective_rate": (0.0 if too_small else g) / eligible if eligible else 0.0,
                "capped": g < requested - 1e-6, "below_minimum": too_small}

    a, b = capped(total_saving), capped(customer_saving)
    programmes.append({
        "key": "erhvervspuljen", "name": ep["name"], "source": ep["source"], "eligible": True,
        "rate": rate, "category": cats[category]["label"], "enterprise": enterprise,
        "requested": requested, "reading_a": a, "reading_b": b,
        "payment": ep["payment"], "payment_month": delay_m + 6,
        "bridge_note": f"Paid after completion: about {delay_m + 6} months after the investment, so the grant "
                       f"({a['grant'] / 1e6:.1f}–{b['grant'] / 1e6:.1f} mDKK) must be bridged until then.",
        "notes": ep["notes"],
        "checklist": [
            "Confirm with Energistyrelsen which saving the 2-year payback floor counts (reading A or B).",
            "The applicant is the customer (savings in its own energy use): the contract must pass the grant "
            "on to the provider.",
            "No binding orders or work before the application is submitted (incentive effect).",
            "Applicant size (small/medium/large) per the EU SME definition: staff, turnover and balance sheet, "
            "including partner and linked companies.",
            "SCOP ≥ 2.3 documented by the supplier (heat-pump category).",
        ],
    })
    # ---- Innovation Fund (small-scale) ----
    inf = GRANT_PROGRAMS["innovation_fund"]
    lo, hi = inf["capex_band_eur"]
    eur = total_capex / EUR_DKK
    ok = lo <= eur <= hi
    need_mw = lo * EUR_DKK / total_capex * mw if total_capex else None  # rough size at which CAPEX reaches the band
    programmes.append({
        "key": "innovation_fund", "name": inf["name"], "source": inf["source"], "eligible": ok,
        "reason": "" if ok else (f"CAPEX EUR {eur / 1e6:.1f}M is below the EUR 2.5M minimum" if eur < lo
                                 else f"CAPEX EUR {eur / 1e6:.1f}M is above the EUR 20M maximum"),
        "size_hint": (f"Roughly {need_mw:.1f} MW and up at today's CAPEX per MW." if not ok and eur < lo and need_mw else ""),
        "rate": 0.60, "requested": 0.60 * total_capex if ok else 0.0,
        "grant": 0.60 * total_capex if ok else 0.0, "capex_eur": eur,
        "payment": inf["payment"], "notes": inf["notes"],
        "checklist": [
            "Degree of innovation is scored first (threshold 9/15): a standard heat-pump install may fail it.",
            "Financial capacity is checked above EUR 60,000: no trading history is a rejection risk.",
            "Full amount only if at least 75% of the planned GHG avoidance is reached.",
        ],
    })
    best = max(programmes, key=lambda p: (p.get("eligible"), p.get("grant") if "grant" in p else p["reading_a"]["grant"]))
    return {"ok": True, "mw": mw, "eligible_cost": eligible, "total_capex": total_capex,
            "first_year_saving_total": total_saving, "first_year_saving_customer": customer_saving,
            "programmes": programmes, "best": best["key"], "model_version": model_version()}
