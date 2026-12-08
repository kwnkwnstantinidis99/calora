"""The calculation engine — orchestrates every other module into one
period-by-period projection. This is the only entry point a UI, the Excel
export, or the sensitivity module needs to call.

Missing-input handling: rather than crashing on the first missing input
partway through a long calculation, `run_projection` first checks whether
every input the engine needs is present (see `REQUIRED_FOR_PROJECTION` /
`InputSet.missing()`). If anything is missing, it returns a `ProjectionResult`
with `periods=[]`, every summary metric `None`, and `errors` listing exactly
what is missing — so a caller (Excel export included) can display that
plainly instead of the program crashing.
"""
from __future__ import annotations

import dataclasses
import math
from dataclasses import dataclass, field
from typing import List, Optional

from . import metrics
from .cashflow import Period
from .debt import DebtPeriod, build_debt_schedule
from .energy import compute_energy, EnergyResult
from .fuel_price import contract_gas_price, gas_price, uses_price_path
from .investment import compute_grant, compute_investment_budget, compute_funding_plan, \
    FundingPlan, GrantResult, InvestmentBudget
from .savings import compute_savings, savings_share_for_period
from .schema import InputSet

# grant_cap is allowed to be None ("no cap supplied") without blocking a run.
# Every other input must have a value for run_projection to compute anything.
NULLABLE_BY_DESIGN = {"grant_cap", "depreciation_years", "depreciation_declining_rate"}
# Emissions inputs feed emissions.py only, never the financial projection,
# so a missing emissions value must not block a run.
NULLABLE_BY_DESIGN |= {"period0_calendar_year", "baseline_fuel_emission_factor",
                       "grid_emission_factor_override", "co2_tax_net_2025", "co2_tax_net_2030"}
# Gas-price-path inputs (fuel_price.py): absent/None = original single-rate behaviour.
# Grant tranches (added 2026-10-02): absent/None = one payment (grant_payment_delay_months).
NULLABLE_BY_DESIGN |= {"grant_upfront_share", "grant_balance_payment_years"}
NULLABLE_BY_DESIGN |= {"gas_price_path", "gas_price_historical_real_escalation",
                       "gas_price_co2_tax_path", "ets2_carbon_price", "ets2_start_year",
                       "baseline_price_basis"}


@dataclass
class ProjectionResult:
    periods: List[Period]
    energy: Optional[EnergyResult]
    budget: Optional[InvestmentBudget]
    grant: Optional[GrantResult]
    funding: Optional[FundingPlan]

    project_npv_pre_grant: Optional[float]
    project_npv_post_grant: Optional[float]
    project_irr_pre_grant: metrics.IRRResult
    project_irr_post_grant: metrics.IRRResult
    equity_irr: metrics.IRRResult

    min_dscr: Optional[float]
    min_dscr_period: Optional[int]
    whole_period_dscr: Optional[float]
    dscr_explanation: Optional[str]
    min_cash_balance: Optional[float]
    min_cash_balance_period: Optional[int]


    warnings: List[str]
    errors: List[str]
    missing_inputs: List[str]

    dscr_covenant: Optional[float] = None
    covenant_breach_periods: List[int] = field(default_factory=list)


def _missing_required_inputs(inputs: InputSet) -> List[str]:
    missing = [i.id for i in inputs.missing() if i.id not in NULLABLE_BY_DESIGN]
    # depreciation_years / depreciation_declining_rate are each required only
    # for the matching depreciation_method -- not both, and not the other one.
    method = inputs.value("depreciation_method")
    if method == "straight_line" and inputs.value("depreciation_years") is None:
        missing.append("depreciation_years")
    elif method == "declining_balance" and inputs.value("depreciation_declining_rate") is None:
        missing.append("depreciation_declining_rate")
    return missing


def run_projection(inputs: InputSet, discount_rate_override: Optional[float] = None) -> ProjectionResult:
    missing = _missing_required_inputs(inputs)
    if missing:
        return ProjectionResult(
            periods=[], energy=None, budget=None, grant=None, funding=None,
            project_npv_pre_grant=None, project_npv_post_grant=None,
            project_irr_pre_grant=metrics.IRRResult(None, "Not computed — required inputs are missing."),
            project_irr_post_grant=metrics.IRRResult(None, "Not computed — required inputs are missing."),
            equity_irr=metrics.IRRResult(None, "Not computed — required inputs are missing."),
            min_dscr=None, min_dscr_period=None, whole_period_dscr=None,
            dscr_explanation="Not computed — required inputs are missing.",
            min_cash_balance=None, min_cash_balance_period=None,
            warnings=[],
            errors=[f"Missing required input: {mid}" for mid in missing],
            missing_inputs=missing,
        )

    warnings: List[str] = []

    horizon = int(round(inputs.require("analysis_horizon_years")))
    contract_years = int(round(inputs.require("contract_duration_years")))
    tenor_years = int(round(inputs.require("loan_tenor_years")))
    grace_years = int(round(inputs.require("loan_grace_period_years")))

    depreciation_method = inputs.require("depreciation_method")
    if depreciation_method not in ("straight_line", "declining_balance"):
        raise NotImplementedError(
            f"depreciation_method={depreciation_method!r} is not implemented -- "
            "supported values: 'straight_line', 'declining_balance'."
        )
    if str(inputs.require("loan_payment_frequency")).lower() != "annual":
        warnings.append(
            "loan_payment_frequency is not 'annual' — this scaffold only computes the "
            "debt schedule at annual granularity; the requested frequency is not yet modelled."
        )
    if horizon < contract_years:
        warnings.append(
            f"analysis_horizon_years ({horizon}) is shorter than contract_duration_years "
            f"({contract_years}) — the projection is truncated before the contract ends."
        )
    if horizon < tenor_years:
        warnings.append(
            f"analysis_horizon_years ({horizon}) is shorter than loan_tenor_years "
            f"({tenor_years}) — the projection is truncated before the loan matures."
        )

    energy = compute_energy(inputs)

    loan_amount = inputs.require("loan_amount")
    budget = compute_investment_budget(inputs, loan_amount=loan_amount)
    grant = compute_grant(inputs, contingency=budget.contingency)
    funding = compute_funding_plan(inputs, budget, grant)
    if funding.funding_gap > 0:
        warnings.append(
            f"Funding gap of {funding.funding_gap:,.0f} DKK: equity + grant + debt do not "
            f"cover the funding requirement as currently specified. The model does not "
            f"auto-plug this — increase a funding source or reduce cost explicitly."
        )
    elif funding.funding_gap < 0:
        warnings.append(
            f"Funding surplus of {-funding.funding_gap:,.0f} DKK: equity + grant + debt "
            f"exceed the funding requirement as currently specified."
        )

    debt_schedule = build_debt_schedule(
        loan_amount=loan_amount,
        interest_rate=inputs.require("loan_interest_rate"),
        tenor_years=tenor_years,
        horizon_years=horizon,
        drawdown_period=0,
        grace_period_years=grace_years,
        balloon_payment=inputs.require("loan_balloon_payment"),
    )

    # ---- Repayment method (added 2026-09-28) ------------------------------
    # "equal_principal" (default): the pre-built schedule above is used as-is.
    # "sculpted": principal each operating period = CFADS / target DSCR -
    # interest (floored at 0, capped at the outstanding balance), so debt
    # service follows the project's cash flow. During non-operating
    # (commissioning) periods no debt service is paid: interest is
    # capitalised onto the balance -- shown as a NEGATIVE principal repayment
    # so the roll-forward opening - principal = closing still holds. Any
    # balance left at the end of the tenor is repaid in full in the final
    # tenor year (and flagged if that pushes DSCR below the target).
    repayment_method = str(inputs.value("loan_repayment_method") or "equal_principal")
    if repayment_method not in ("equal_principal", "sculpted"):
        raise NotImplementedError(
            f"loan_repayment_method={repayment_method!r} -- supported: 'equal_principal', 'sculpted'."
        )
    sculpted = repayment_method == "sculpted"
    sculpt_target = float(inputs.value("sculpting_target_dscr") or 1.40) if sculpted else None
    loan_rate = inputs.require("loan_interest_rate")
    sculpt_balance = debt_schedule[0].closing_debt

    commissioning_delay_months = inputs.require("commissioning_delay_months")
    if commissioning_delay_months % 12 != 0:
        warnings.append(
            f"commissioning_delay_months={commissioning_delay_months} is not a whole number "
            f"of years — this annual model rounds it up to "
            f"{math.ceil(commissioning_delay_months / 12)} year(s); model at monthly "
            f"granularity if the sub-year timing matters."
        )
    commissioning_delay_years = math.ceil(commissioning_delay_months / 12) if commissioning_delay_months > 0 else 0

    # ---- Grant payment profile -------------------------------------------
    # Default: one payment, grant_payment_delay_months after the investment.
    # Tranches (added 2026-10-02, Innovation Fund style): grant_upfront_share
    # paid in period 0, the rest evenly over the first
    # grant_balance_payment_years operating years.
    upfront_share = inputs.value("grant_upfront_share") if "grant_upfront_share" in inputs else None
    tranche_mode = grant.grant_expected and upfront_share is not None
    tranche_years = 0
    if tranche_mode:
        if not 0.0 <= float(upfront_share) <= 1.0:
            raise ValueError("grant_upfront_share must be between 0 and 1")
        tranche_years = int(round(inputs.value("grant_balance_payment_years") or 3))
        if tranche_years < 1:
            raise ValueError("grant_balance_payment_years must be at least 1")
    grant_delay_months = grant.payment_delay_months
    if grant.grant_expected and not tranche_mode and grant_delay_months % 12 != 0:
        warnings.append(
            f"grant_payment_delay_months={grant_delay_months} is not a whole number of "
            f"years — rounded up to {math.ceil(grant_delay_months / 12)} year(s)."
        )
    grant_receipt_period = math.ceil(grant_delay_months / 12) if (grant.grant_expected and grant_delay_months > 0) else 0
    if tranche_mode:
        grant_receipt_period = 0

    def grant_cash_in(period: int, operating_index: int) -> float:
        """Grant cash received in a period, under either payment profile."""
        if not grant.grant_expected:
            return 0.0
        if not tranche_mode:
            return grant.expected_cash if period == grant_receipt_period else 0.0
        if period == 0:
            return grant.expected_cash * float(upfront_share)
        if 1 <= operating_index <= tranche_years:
            return grant.expected_cash * (1.0 - float(upfront_share)) / tranche_years
        return 0.0

    if tranche_mode:
        last_tranche_period = commissioning_delay_years + tranche_years
        if last_tranche_period > horizon:
            warnings.append(
                f"Grant tranches run to period {last_tranche_period}, beyond the analysis horizon "
                f"({horizon}) -- the tranches after the horizon are not counted."
            )
        if float(upfront_share) < 1.0:
            warnings.append(
                f"Grant paid in tranches: {float(upfront_share):.0%} at the investment, the rest over "
                f"the first {tranche_years} operating year(s) -- the interim shortfall shows up "
                f"in the cash balance."
            )
    elif grant.grant_expected and grant_receipt_period > 0:
        warnings.append(
            f"Grant cash is not expected until period {grant_receipt_period}, after the "
            f"investment period — the model does not backfill this gap; the interim "
            f"shortfall shows up in the cash balance for periods 0..{grant_receipt_period - 1}."
        )

    tax_rate = inputs.require("corporate_tax_rate")
    depreciable_base = budget.equipment + budget.installation_integration + \
        budget.one_time_project_costs + budget.contingency

    annual_depreciation = 0.0
    depreciation_years = 0
    declining_rate = 0.0
    book_value_remaining = 0.0
    if depreciation_method == "straight_line":
        depreciation_years = int(round(inputs.require("depreciation_years")))
        annual_depreciation = depreciable_base / depreciation_years if depreciation_years > 0 else 0.0
    else:  # declining_balance
        declining_rate = inputs.require("depreciation_declining_rate")
        book_value_remaining = depreciable_base

    corporate_overhead = inputs.require("corporate_overhead")
    # Payroll (added 2026-09-29): staff cost charged only once the project
    # earns revenue (contract active), escalating from the first operating
    # year. Optional inputs -- absent means 0, so older input sets still run.
    payroll_base = float(inputs.value("payroll_annual") or 0.0)
    payroll_esc = float(inputs.value("payroll_escalation") or 0.0)
    wc_change = inputs.require("annual_working_capital_change")
    equity = inputs.require("equity_contribution")

    elec_esc = inputs.require("electricity_price_escalation")
    fuel_esc = inputs.require("fuel_price_escalation")
    base_elec_price = inputs.require("electricity_price")
    base_fuel_price = inputs.require("baseline_fuel_price")
    # Gas price path (added 2026-10-01): commodity + CO2 tax + optional ETS2,
    # by calendar year -- see fuel_price.py. Older input sets without these
    # inputs keep the original base * (1 + escalation)^(n-1) behaviour.
    price_path = uses_price_path(inputs)
    year0 = int(round(inputs.value("period0_calendar_year"))) if price_path else None

    # Running net-operating-loss carryforward pools (Danish corporate tax
    # allows losses to be carried forward indefinitely against future
    # taxable profit). Kept separate for the levered view (post-interest
    # taxable_profit) and the unlevered/project view (pre-interest
    # unlevered_taxable_profit), since those are two different profit
    # series with their own sign patterns. SIMPLIFICATION: Denmark also
    # limits offsetting losses above an indexed threshold (~9.135m DKK in
    # 2023 terms) to 60% of the profit above that threshold in a single
    # year ("underskudsfremfoerselsbegraensning") -- that partial-offset
    # cap is NOT modelled here; full offset is assumed. For a project at
    # this scale that is unlikely to bind in most years, but it means tax
    # could be modestly understated in an unusually large single profit
    # year following unusually large losses.
    loss_carryforward_levered = 0.0
    loss_carryforward_unlevered = 0.0

    periods: List[Period] = []

    # ---- Period 0: initial investment period -----------------------------
    d0 = debt_schedule[0]
    grant_cash_0 = grant_cash_in(0, 1 - commissioning_delay_years)
    p0 = Period(
        period=0, is_investment_period=True, is_operating=False, contract_active=False,
        capex=budget.total,
        grant_cash_receipt=grant_cash_0,
        equity_cash_movement=equity,
        debt_opening=d0.opening_debt, debt_drawdown=d0.drawdown, debt_interest=d0.interest,
        debt_principal_repayment=d0.principal_repayment, debt_closing=d0.closing_debt,
        total_debt_service=d0.total_debt_service,
        interest=d0.interest,
        unlevered_cash_flow_pre_grant=-budget.total,
        unlevered_cash_flow_post_grant=-budget.total + grant_cash_0,
    )
    p0.opening_cash = 0.0
    p0.closing_cash = (
        p0.opening_cash - p0.capex + p0.equity_cash_movement + p0.debt_drawdown
        + p0.grant_cash_receipt - p0.total_debt_service
    )
    # No operations in the investment period, so no operating cash generation;
    # total_debt_service is 0 by construction (see debt.py), so DSCR is
    # correctly "not applicable" here via the same >0 check used elsewhere.
    p0.cfads = 0.0
    p0.dscr = (p0.cfads / p0.total_debt_service) if p0.total_debt_service > 0 else None
    periods.append(p0)

    prev_closing_cash = p0.closing_cash

    for n in range(1, horizon + 1):
        operating_index = n - commissioning_delay_years  # 1-based once operating
        is_operating = operating_index >= 1
        contract_active = is_operating and operating_index <= contract_years

        d = debt_schedule[n]
        if sculpted:
            _open = sculpt_balance
            _int = _open * loan_rate if n <= tenor_years else 0.0
            d = DebtPeriod(period=n, opening_debt=_open, drawdown=0.0, interest=_int,
                           principal_repayment=0.0, closing_debt=_open)

        useful_heat = electricity_mwh = baseline_fuel_mwh = None
        elec_price = fuel_price = None
        savings_result = None

        if is_operating:
            elec_price = base_elec_price * (1.0 + elec_esc) ** (operating_index - 1)
            if price_path:
                actual_gas = gas_price(inputs, operating_index, year0 + n)
                fuel_price = actual_gas.total
                contract_price = contract_gas_price(inputs, actual_gas)
            else:
                fuel_price = base_fuel_price * (1.0 + fuel_esc) ** (operating_index - 1)
                contract_price = fuel_price
            useful_heat = energy.useful_heat_mwh
            electricity_mwh = energy.electricity_consumption_mwh
            baseline_fuel_mwh = energy.baseline_fuel_consumption_mwh

            def _savings_at(price):
                return compute_savings(
                    energy,
                    baseline_fuel_price=price,
                    avoidable_baseline_nonfuel_costs=inputs.require("genuinely_avoidable_baseline_nonfuel_costs"),
                    electricity_price=elec_price,
                    additional_customer_fixed_electricity_charges=inputs.require(
                        "additional_customer_fixed_electricity_charges"
                    ),
                    customer_paid_heat_pump_opex=inputs.require("customer_paid_heat_pump_opex"),
                    savings_share=savings_share_for_period(inputs, operating_index),
                    zero_fee_on_negative_savings=bool(inputs.require("zero_fee_on_negative_savings")),
                )

            # Customer's real saving uses the ACTUAL gas price; the provider's fee
            # uses the CONTRACT baseline price (baseline_price_basis). Identical
            # unless the deal locks or splits the price (added 2026-10-01).
            savings_result = _savings_at(fuel_price)
            if abs(contract_price - fuel_price) > 1e-9:
                fee = _savings_at(contract_price).provider_revenue
                savings_result = dataclasses.replace(
                    savings_result, provider_revenue=fee,
                    customer_net_saving=savings_result.savings_before_fee - fee)

        revenue = savings_result.provider_revenue if (savings_result and contract_active) else 0.0
        provider_opex = (
            inputs.require("provider_paid_maintenance_cost")
            + inputs.require("provider_paid_insurance_cost")
            + inputs.require("provider_paid_repair_reserve_cost")
        ) if contract_active else 0.0

        payroll_n = payroll_base * (1.0 + payroll_esc) ** (operating_index - 1) if contract_active else 0.0
        ebitda = revenue - provider_opex - corporate_overhead - payroll_n

        dep_index = operating_index  # depreciation starts when operating begins, regardless of contract
        if depreciation_method == "straight_line":
            depreciation = annual_depreciation if (is_operating and dep_index <= depreciation_years) else 0.0
        else:  # declining_balance -- book value shrinks each year; final settlement at n == horizon
            if is_operating and book_value_remaining > 0:
                depreciation = book_value_remaining if n == horizon else book_value_remaining * declining_rate
                book_value_remaining -= depreciation
            else:
                depreciation = 0.0

        taxable_profit = ebitda - depreciation - d.interest
        if taxable_profit > 0.0:
            levered_offset = min(loss_carryforward_levered, taxable_profit)
            loss_carryforward_levered -= levered_offset
            tax = (taxable_profit - levered_offset) * tax_rate
        else:
            loss_carryforward_levered += -taxable_profit
            tax = 0.0
        net_income = taxable_profit - tax

        unlevered_taxable_profit = ebitda - depreciation
        if unlevered_taxable_profit > 0.0:
            unlevered_offset = min(loss_carryforward_unlevered, unlevered_taxable_profit)
            loss_carryforward_unlevered -= unlevered_offset
            unlevered_tax = (unlevered_taxable_profit - unlevered_offset) * tax_rate
        else:
            loss_carryforward_unlevered += -unlevered_taxable_profit
            unlevered_tax = 0.0
        capex_replacement = 0.0  # no major-replacement schedule modelled in this scaffold
        wc_change_period = wc_change if is_operating else 0.0
        unlevered_cf_pre_grant = ebitda - unlevered_tax - capex_replacement - wc_change_period

        grant_cash_n = grant_cash_in(n, operating_index)
        unlevered_cf_post_grant = unlevered_cf_pre_grant + grant_cash_n

        if sculpted:
            _cfads_pre = ebitda - tax - capex_replacement - wc_change_period
            _open, _int = d.opening_debt, d.interest
            if _open <= 0 or n > tenor_years:
                _prin = 0.0
            elif not is_operating:
                _prin = -_int  # capitalise interest during commissioning
            elif n == tenor_years:
                _prin = _open  # clear any remaining balance at maturity
                if _cfads_pre / (_prin + _int) < sculpt_target:
                    warnings.append(
                        f"Sculpted loan: final-year (period {n}) repayment of "
                        f"{_prin:,.0f} DKK pushes DSCR below the {sculpt_target:.2f}x target."
                    )
            else:
                _prin = min(max(_cfads_pre / sculpt_target - _int, 0.0), _open)
            d = DebtPeriod(period=n, opening_debt=_open, drawdown=0.0, interest=_int,
                           principal_repayment=_prin, closing_debt=_open - _prin)
            sculpt_balance = d.closing_debt

        cfo = net_income + depreciation - wc_change_period
        financing = -d.principal_repayment + d.drawdown + grant_cash_n
        investing = -capex_replacement
        closing_cash = prev_closing_cash + cfo + financing + investing

        cfads = ebitda - tax - capex_replacement - wc_change_period
        # DSCR is only a meaningful covenant test once the project is actually
        # operating (past commissioning_delay_months) -- during that delay
        # there is no revenue by construction, so a covenant test against
        # already-running debt service (interest, and principal unless a
        # grace period is set) produces a wildly negative, meaningless ratio,
        # not a real signal about project health. Reported as N/A instead,
        # same as period 0 and periods past the loan tenor.
        dscr = (cfads / d.total_debt_service) if (d.total_debt_service > 0 and is_operating) else None

        p = Period(
            period=n, is_investment_period=False, is_operating=is_operating, contract_active=contract_active,
            useful_heat_mwh=useful_heat, electricity_consumption_mwh=electricity_mwh,
            baseline_fuel_consumption_mwh=baseline_fuel_mwh,
            electricity_price=elec_price, baseline_fuel_price=fuel_price,
            baseline_comparable_cost=(savings_result.baseline_comparable_cost if savings_result else None),
            customer_heat_pump_cost_before_fee=(
                savings_result.customer_heat_pump_cost_before_fee if savings_result else None
            ),
            savings_before_fee=(savings_result.savings_before_fee if savings_result else None),
            customer_net_saving=(savings_result.customer_net_saving if savings_result else None),
            provider_service_revenue=revenue,
            provider_paid_operating_costs=provider_opex,
            corporate_overhead=corporate_overhead,
            payroll=payroll_n,
            ebitda=ebitda,
            depreciation=depreciation,
            interest=d.interest,
            taxable_profit=taxable_profit,
            tax=tax,
            net_income=net_income,
            unlevered_taxable_profit=unlevered_taxable_profit,
            unlevered_tax=unlevered_tax,
            unlevered_cash_flow_pre_grant=unlevered_cf_pre_grant,
            unlevered_cash_flow_post_grant=unlevered_cf_post_grant,
            capex=capex_replacement,
            working_capital_change=wc_change_period,
            grant_cash_receipt=grant_cash_n,
            equity_cash_movement=0.0,
            debt_opening=d.opening_debt, debt_drawdown=d.drawdown, debt_interest=d.interest,
            debt_principal_repayment=d.principal_repayment, debt_closing=d.closing_debt,
            total_debt_service=d.total_debt_service,
            opening_cash=prev_closing_cash,
            closing_cash=closing_cash,
            cfads=cfads,
            dscr=dscr,
        )
        periods.append(p)
        prev_closing_cash = closing_cash

    if depreciation_method == "declining_balance" and book_value_remaining > 1.0:
        warnings.append(
            f"Declining-balance depreciation left {book_value_remaining:,.0f} DKK of "
            f"un-depreciated book value at the end of the projection -- the final-period "
            f"settlement only fires while the asset is still operating at n == horizon. "
            f"Check commissioning_delay_months / analysis_horizon_years."
        )

    # ---- Summary metrics ---------------------------------------------------
    discount_rate = discount_rate_override if discount_rate_override is not None else inputs.require("discount_rate_project")

    pre_grant_flows = [p.unlevered_cash_flow_pre_grant for p in periods]
    post_grant_flows = [p.unlevered_cash_flow_post_grant for p in periods]

    project_npv_pre_grant = metrics.npv(discount_rate, pre_grant_flows)
    project_npv_post_grant = metrics.npv(discount_rate, post_grant_flows)
    project_irr_pre_grant = metrics.irr(pre_grant_flows)
    project_irr_post_grant = metrics.irr(post_grant_flows)

    equity_irr = metrics.IRRResult(
        None,
        "Not computed: equity IRR requires actual equity contributions and distributions "
        "to be explicitly modelled (this scaffold retains all cash in the company and "
        "models a single equity injection at period 0 with no distribution policy)."
    )

    cfads_series = [p.cfads for p in periods]
    # Same not-yet-operating exclusion as the per-period dscr field above,
    # applied here so the summary min_dscr doesn't get dominated by a
    # pre-revenue commissioning-delay period either -- zero out debt service
    # for non-operating periods so compute_dscr's own `ds > 0` check treats
    # them as not applicable, while keeping list length/index aligned with
    # `periods` (index i == period i) for min_dscr_period to stay correct.
    debt_service_series = [
        p.total_debt_service if p.is_operating else 0.0 for p in periods
    ]
    dscr_result = metrics.compute_dscr(cfads_series, debt_service_series)

    covenant = inputs.value("dscr_covenant")
    breach_periods = [p.period for p in periods
                      if covenant is not None and p.dscr is not None and p.dscr < covenant]
    if breach_periods:
        warnings.append(
            f"DSCR below the {covenant:.2f}x covenant in period(s) {breach_periods}."
        )

    closing_cash_series = [(p.period, p.closing_cash) for p in periods]
    min_period, min_cash = min(closing_cash_series, key=lambda pc: pc[1])
    return ProjectionResult(
        periods=periods, energy=energy, budget=budget, grant=grant, funding=funding,
        project_npv_pre_grant=project_npv_pre_grant, project_npv_post_grant=project_npv_post_grant,
        project_irr_pre_grant=project_irr_pre_grant, project_irr_post_grant=project_irr_post_grant,
        equity_irr=equity_irr,
        min_dscr=dscr_result.minimum, min_dscr_period=dscr_result.minimum_period,
        whole_period_dscr=dscr_result.whole_period,
        dscr_explanation=dscr_result.explanation,
        min_cash_balance=min_cash, min_cash_balance_period=min_period,
        dscr_covenant=covenant, covenant_breach_periods=breach_periods,
        warnings=warnings, errors=[], missing_inputs=[],
    )
