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

    # Added 2026-12-14. min_dscr / whole_period_dscr above are the COVENANT
    # view (operating periods only); these include the commissioning year(s).
    min_dscr_all: Optional[float] = None
    min_dscr_all_period: Optional[int] = None
    avg_dscr: Optional[float] = None             # mean of yearly DSCRs, commissioning included
    avg_dscr_operating: Optional[float] = None   # mean of yearly DSCRs, operating years only
    # Basis of the figures: every amount is REAL (period-0 kroner).
    price_basis: str = "real"
    inflation_rate: float = 0.0
    discount_rate_used: Optional[float] = None   # real rate actually used to discount
    discount_rate_basis: str = "real"            # basis of the discount_rate_project input
    loan_rate_nominal: Optional[float] = None
    loan_rate_real: Optional[float] = None       # Fisher-equivalent real cost of debt
    grant_tax_treatment: str = "exempt"
    residual_value: float = 0.0                  # real DKK, received at disposal_period
    working_capital_release: float = 0.0         # real DKK
    disposal_period: Optional[int] = None
    project_irr_post_grant_nominal: Optional[float] = None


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

    # ---- Real terms (added 2026-12-14) ------------------------------------
    # Every price, cost and escalation in the inputs is REAL (period-0
    # kroner). Contracts fixed in kroner are NOMINAL and lose real value with
    # inflation, so they are converted here, period by period, with the
    # deflator 1 / (1 + inflation)^n:
    #   - the loan (balance, interest, principal): the schedule is built at the
    #     bank's nominal rate and each payment is deflated. That is the same
    #     as carrying the debt at the Fisher real rate (1 + i) / (1 + pi) - 1;
    #   - tax depreciation and loss carry-forwards (historic cost, in kroner);
    #   - the grant (a fixed kroner amount) and the funded working capital and
    #     liquidity reserve when they are released.
    # Cash held by the company is assumed to earn interest equal to inflation
    # (zero real interest), so the cash balance needs no deflating.
    # inflation_rate = 0 reproduces the original (no inflation) model exactly.
    inflation = float(_opt(inputs, "inflation_rate", 0.0) or 0.0)
    if inflation <= -1.0:
        raise ValueError("inflation_rate must be above -100%")

    def deflator(n: int) -> float:
        return 1.0 / (1.0 + inflation) ** n

    # ---- End of the contract: disposal, residual value, releases ---------
    # (added 2026-12-14) The asset leaves the company when the contract ends
    # (or at the end of the horizon, if that comes first): it is sold or
    # handed over at its residual value, the funded working capital and
    # liquidity reserve are released, and overhead stops. Nothing happens
    # after that period.
    last_contract_period = commissioning_delay_years + contract_years
    disposal_period = min(last_contract_period, horizon)
    years_operated = max(0, disposal_period - commissioning_delay_years)
    gross_base = budget.equipment + budget.installation_integration + \
        budget.one_time_project_costs + budget.contingency
    rv_method = str(_opt(inputs, "residual_value_method", "none") or "none")
    if rv_method not in ("none", "linear_life"):
        raise NotImplementedError(
            f"residual_value_method={rv_method!r} -- supported: 'none', 'linear_life'.")
    residual_value_real = 0.0
    if rv_method == "linear_life":
        life = float(_opt(inputs, "technical_lifetime_years", 20) or 20)
        capture = float(_opt(inputs, "residual_value_capture", 0.0) or 0.0)
        remaining = max(0.0, 1.0 - years_operated / life) if life > 0 else 0.0
        residual_value_real = gross_base * remaining * capture
    release_wc = bool(_opt(inputs, "release_working_capital_at_end", 1))
    wc_release_nominal = (budget.initial_working_capital + budget.liquidity_reserve) if release_wc else 0.0
    if disposal_period < horizon:
        warnings.append(
            f"The contract ends in period {disposal_period}, before the end of the horizon "
            f"({horizon}): the asset is disposed of then and periods {disposal_period + 1}.."
            f"{horizon} carry no cash flows.")

    # ---- Grant tax treatment (added 2026-12-14) ---------------------------
    # "reduce_base" (default): the grant reduces the tax depreciation base
    #     (Danish AL section 44-style treatment of investment grants).
    # "taxable": the grant is taxable income in the year it is received.
    # "exempt": neither (the original behaviour -- overstates the benefit).
    grant_tax = str(_opt(inputs, "grant_tax_treatment", "exempt") or "exempt")
    if grant_tax not in ("reduce_base", "taxable", "exempt"):
        raise NotImplementedError(
            f"grant_tax_treatment={grant_tax!r} -- supported: 'reduce_base', 'taxable', 'exempt'.")
    grant_total_nominal = grant.expected_cash if grant.grant_expected else 0.0
    net_base = max(0.0, gross_base - grant_total_nominal) if grant_tax == "reduce_base" else gross_base

    if depreciation_method == "straight_line":
        depreciation_years = int(round(inputs.require("depreciation_years")))
    else:
        declining_rate = inputs.require("depreciation_declining_rate")

    def depreciation_schedule(base: float):
        """Nominal tax depreciation by period, and the book value written off
        at disposal (deducted against the sale proceeds)."""
        dep = [0.0] * (horizon + 1)
        book = base
        for n in range(1, disposal_period + 1):
            op = n - commissioning_delay_years
            if op < 1:
                continue
            if depreciation_method == "straight_line":
                d = base / depreciation_years if (depreciation_years > 0 and op <= depreciation_years) else 0.0
            else:
                d = book * declining_rate
            d = min(d, book)
            dep[n] = d
            book -= d
        return dep, book

    dep_gross, book_left_gross = depreciation_schedule(gross_base)
    dep_net, book_left_net = depreciation_schedule(net_base)

    corporate_overhead = inputs.require("corporate_overhead")
    # O&M multiplier (added 2026-12-14): 1 = the provider costs as entered.
    # Lets the Monte Carlo vary O&M without touching the individual lines.
    opex_factor = float(_opt(inputs, "opex_uncertainty_factor", 1.0))
    # Payroll (added 2026-09-29): staff cost charged only once the project
    # earns revenue (contract active), escalating (real) from the first
    # operating year. Optional inputs -- absent means 0.
    payroll_base = float(inputs.value("payroll_annual") or 0.0)
    payroll_esc = float(inputs.value("payroll_escalation") or 0.0)
    wc_change = inputs.require("annual_working_capital_change")
    equity = inputs.require("equity_contribution")

    elec_esc = inputs.require("electricity_price_escalation")
    fuel_esc = inputs.require("fuel_price_escalation")
    base_elec_price = inputs.require("electricity_price")
    base_fuel_price = inputs.require("baseline_fuel_price")
    price_path = uses_price_path(inputs)
    year0 = int(round(inputs.value("period0_calendar_year"))) if price_path else None

    # Loss carry-forward pools, one per tax view: levered (the company's
    # actual tax, after interest, with the grant's tax effect), unlevered
    # pre-grant and unlevered post-grant. Pools are kroner amounts, so they
    # are kept in real terms and eroded by inflation each year.
    # SIMPLIFICATION: the Danish 60% loss-offset limit above ~9.1m DKK is not
    # modelled (full offset assumed).
    class _Pool:
        def __init__(self):
            self.loss = 0.0

        def tax(self, taxable: float) -> float:
            self.loss /= (1.0 + inflation)
            if taxable > 0.0:
                use = min(self.loss, taxable)
                self.loss -= use
                return (taxable - use) * tax_rate
            self.loss += -taxable
            return 0.0

    pool_levered, pool_pre, pool_post = _Pool(), _Pool(), _Pool()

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
        deflator=1.0,
    )
    p0.opening_cash = 0.0
    p0.closing_cash = (
        p0.opening_cash - p0.capex + p0.equity_cash_movement + p0.debt_drawdown
        + p0.grant_cash_receipt - p0.total_debt_service
    )
    p0.cfads = 0.0
    p0.dscr = (p0.cfads / p0.total_debt_service) if p0.total_debt_service > 0 else None
    periods.append(p0)

    prev_closing_cash = p0.closing_cash
    # A taxable grant received in period 0 (no tax computed there) is taxed in period 1.
    pending_grant_income_nominal = grant_cash_0 if grant_tax == "taxable" else 0.0
    cumulative_wc_change = 0.0
    sculpt_balance = debt_schedule[0].closing_debt  # nominal

    for n in range(1, horizon + 1):
        operating_index = n - commissioning_delay_years  # 1-based once operating
        in_life = n <= disposal_period
        is_operating = operating_index >= 1 and in_life
        contract_active = is_operating and operating_index <= contract_years
        defl = deflator(n)

        d = debt_schedule[n]  # nominal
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
        ) * opex_factor if contract_active else 0.0

        payroll_n = payroll_base * (1.0 + payroll_esc) ** (operating_index - 1) if contract_active else 0.0
        overhead_n = corporate_overhead if in_life else 0.0
        ebitda = revenue - provider_opex - overhead_n - payroll_n

        # Disposal at the end of the contract (real kroner).
        is_disposal = n == disposal_period
        residual_n = residual_value_real if is_disposal else 0.0
        wc_release_n = (wc_release_nominal * defl + cumulative_wc_change) if (is_disposal and release_wc) else 0.0

        # Depreciation, real: nominal allowance x deflator. At disposal the
        # remaining book value is deducted against the (taxable) proceeds.
        def _dep_real(dep, book_left):
            x = dep[n]
            if is_disposal:
                x += book_left
            return x * defl

        depreciation = _dep_real(dep_net, book_left_net)        # the company's books
        depreciation_pre = _dep_real(dep_gross, book_left_gross)

        # Grant income, real, when taxable.
        grant_cash_n = grant_cash_in(n, operating_index)
        grant_cash_n_real = grant_cash_n * defl
        grant_income_real = 0.0
        if grant_tax == "taxable":
            grant_income_real = (grant_cash_n + pending_grant_income_nominal) * defl
            pending_grant_income_nominal = 0.0

        # Interest, real (nominal schedule x deflator).
        interest_real = d.interest * defl

        taxable_profit = ebitda + residual_n - depreciation - interest_real + grant_income_real
        tax = pool_levered.tax(taxable_profit)
        net_income = taxable_profit - tax

        unlevered_taxable_profit = ebitda + residual_n - depreciation_pre
        unlevered_tax = pool_pre.tax(unlevered_taxable_profit)
        unlevered_taxable_post = ebitda + residual_n - depreciation + grant_income_real
        unlevered_tax_post = pool_post.tax(unlevered_taxable_post)

        capex_replacement = 0.0  # no major-replacement schedule modelled in this scaffold
        wc_change_period = wc_change if (is_operating and contract_active) else 0.0
        cumulative_wc_change += wc_change_period
        unlevered_cf_pre_grant = ebitda - unlevered_tax - capex_replacement - wc_change_period \
            + residual_n + wc_release_n
        unlevered_cf_post_grant = ebitda - unlevered_tax_post - capex_replacement - wc_change_period \
            + residual_n + wc_release_n + grant_cash_n_real

        # CFADS includes the disposal proceeds and the released working capital
        # in the disposal year: the tax on the sale is in `tax`, so leaving the
        # proceeds out would show a false dip in DSCR that year.
        cfads = ebitda - tax - capex_replacement - wc_change_period + residual_n + wc_release_n

        if sculpted:
            _open, _int = d.opening_debt, d.interest
            if _open <= 0 or n > tenor_years:
                _prin = 0.0
            elif not is_operating:
                _prin = -_int  # capitalise interest during commissioning
            elif n == tenor_years:
                _prin = _open  # clear any remaining balance at maturity
                if cfads / ((_prin + _int) * defl) < sculpt_target:
                    warnings.append(
                        f"Sculpted loan: final-year (period {n}) repayment of "
                        f"{_prin:,.0f} DKK pushes DSCR below the {sculpt_target:.2f}x target."
                    )
            else:
                # sculpt in real terms: real debt service = real CFADS / target
                _prin = min(max(cfads / sculpt_target / defl - _int, 0.0), _open)
            d = DebtPeriod(period=n, opening_debt=_open, drawdown=0.0, interest=_int,
                           principal_repayment=_prin, closing_debt=_open - _prin)
            sculpt_balance = d.closing_debt

        principal_real = d.principal_repayment * defl
        debt_service_real = d.total_debt_service * defl

        cfo = net_income + depreciation - wc_change_period + wc_release_n
        financing = -principal_real + d.drawdown * defl + grant_cash_n_real
        investing = -capex_replacement
        closing_cash = prev_closing_cash + cfo + financing + investing

        # DSCR (changed 2026-12-14): computed for EVERY period with debt
        # service, including the commissioning year(s) before revenue -- that
        # ratio is negative or low by construction and is reported as it is.
        # The covenant test (min_dscr, covenant breaches) still looks only at
        # operating periods; min_dscr_all / avg_dscr include commissioning.
        dscr = (cfads / debt_service_real) if debt_service_real > 1e-9 else None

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
            corporate_overhead=overhead_n,
            payroll=payroll_n,
            ebitda=ebitda,
            depreciation=depreciation,
            interest=interest_real,
            taxable_profit=taxable_profit,
            tax=tax,
            net_income=net_income,
            unlevered_taxable_profit=unlevered_taxable_profit,
            unlevered_tax=unlevered_tax,
            unlevered_tax_post_grant=unlevered_tax_post,
            unlevered_cash_flow_pre_grant=unlevered_cf_pre_grant,
            unlevered_cash_flow_post_grant=unlevered_cf_post_grant,
            capex=capex_replacement,
            working_capital_change=wc_change_period,
            working_capital_release=wc_release_n,
            residual_value=residual_n,
            grant_cash_receipt=grant_cash_n_real,
            equity_cash_movement=0.0,
            debt_opening=d.opening_debt, debt_drawdown=d.drawdown, debt_interest=d.interest,
            debt_principal_repayment=d.principal_repayment, debt_closing=d.closing_debt,
            total_debt_service=debt_service_real,
            debt_principal_repayment_real=principal_real,
            opening_cash=prev_closing_cash,
            closing_cash=closing_cash,
            cfads=cfads,
            dscr=dscr,
            deflator=defl,
        )
        periods.append(p)
        prev_closing_cash = closing_cash

    if last_contract_period > horizon:
        warnings.append(
            f"The contract runs to period {last_contract_period}, beyond the horizon ({horizon}): the "
            f"asset is valued at the end of the horizon instead.")

    # ---- Summary metrics ---------------------------------------------------
    # The cash flows are real, so they are discounted at a REAL rate. The
    # discount-rate input is read in the basis given by discount_rate_basis
    # ("nominal" by default, like a quoted WACC or bank rate) and converted
    # with the Fisher relation (1 + r_real) = (1 + r_nominal) / (1 + inflation).
    discount_rate_input = discount_rate_override if discount_rate_override is not None \
        else inputs.require("discount_rate_project")
    discount_basis = str(_opt(inputs, "discount_rate_basis", "real") or "real")
    if discount_basis not in ("nominal", "real"):
        raise NotImplementedError(f"discount_rate_basis={discount_basis!r} -- supported: 'nominal', 'real'.")
    discount_rate = fisher_real(discount_rate_input, inflation) if discount_basis == "nominal" \
        else discount_rate_input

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
    # Covenant view (min_dscr, whole_period_dscr): operating periods only --
    # zero out debt service for non-operating periods so compute_dscr treats
    # them as not applicable, keeping index i == period i.
    debt_service_series = [
        p.total_debt_service if p.is_operating else 0.0 for p in periods
    ]
    dscr_result = metrics.compute_dscr(cfads_series, debt_service_series)
    # Full view (added 2026-12-14): every period with debt service, including
    # the commissioning year(s), plus the plain average of the yearly ratios.
    dscr_all = metrics.compute_dscr(cfads_series, [p.total_debt_service for p in periods])
    yearly_all = [v for v in dscr_all.per_period if v is not None]
    yearly_operating = [v for v in dscr_result.per_period if v is not None]
    avg_dscr = sum(yearly_all) / len(yearly_all) if yearly_all else None
    avg_dscr_operating = sum(yearly_operating) / len(yearly_operating) if yearly_operating else None
    commissioning_ds = [p for p in periods if not p.is_operating and p.total_debt_service > 1e-9
                        and not p.is_investment_period]
    if commissioning_ds:
        worst = min(commissioning_ds, key=lambda p: p.dscr)
        warnings.append(
            f"Debt service of {sum(p.total_debt_service for p in commissioning_ds):,.0f} DKK is paid "
            f"before any revenue, in period(s) {[p.period for p in commissioning_ds]}: DSCR there is "
            f"{worst.dscr:.2f}x. It counts in the minimum and average DSCR including commissioning, "
            f"not in the lender's operating-year test.")

    covenant = inputs.value("dscr_covenant")
    breach_periods = [p.period for p in periods
                      if covenant is not None and p.is_operating and p.dscr is not None and p.dscr < covenant]
    if breach_periods:
        warnings.append(
            f"DSCR below the {covenant:.2f}x covenant in period(s) {breach_periods}."
        )

    closing_cash_series = [(p.period, p.closing_cash) for p in periods]
    min_period, min_cash = min(closing_cash_series, key=lambda pc: pc[1])
    if min_cash < -1.0:
        warnings.append(
            f"Cash balance goes negative: {min_cash:,.0f} DKK in period {min_period}. The model does "
            f"not fund this automatically -- it needs more equity, a grace period or a reserve.")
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
        min_dscr_all=dscr_all.minimum, min_dscr_all_period=dscr_all.minimum_period,
        avg_dscr=avg_dscr, avg_dscr_operating=avg_dscr_operating,
        price_basis="real", inflation_rate=inflation,
        discount_rate_used=discount_rate, discount_rate_basis=discount_basis,
        loan_rate_nominal=float(inputs.require("loan_interest_rate")),
        loan_rate_real=fisher_real(float(inputs.require("loan_interest_rate")), inflation),
        grant_tax_treatment=grant_tax,
        residual_value=residual_value_real, working_capital_release=sum(p.working_capital_release for p in periods),
        disposal_period=disposal_period,
        project_irr_post_grant_nominal=(None if project_irr_post_grant.value is None
                                        else (1 + project_irr_post_grant.value) * (1 + inflation) - 1),
    )


def fisher_real(nominal_rate: float, inflation: float) -> float:
    """Fisher relation: (1 + real) = (1 + nominal) / (1 + inflation)."""
    return (1.0 + nominal_rate) / (1.0 + inflation) - 1.0


def real_discount_rate(inputs: InputSet, rate: Optional[float] = None) -> float:
    """The discount rate the engine actually uses: real, matching the real
    cash flows and the real IRRs. Compare IRRs with this, not with the raw
    discount_rate_project input (which is nominal by default)."""
    r = float(inputs.require("discount_rate_project") if rate is None else rate)
    basis = _opt(inputs, "discount_rate_basis", "real")
    return fisher_real(r, float(_opt(inputs, "inflation_rate", 0.0))) if basis == "nominal" else r


def _opt(inputs: InputSet, input_id: str, default):
    """Value of an optional input; `default` when the InputSet lacks it or it is None."""
    if input_id not in inputs:
        return default
    v = inputs.value(input_id)
    return default if v is None else v
