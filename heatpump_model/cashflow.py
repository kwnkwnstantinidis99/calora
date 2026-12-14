"""The period-by-period record produced by the engine.

One `Period` per row: period 0 is the initial investment period, periods
1..horizon are annual operating periods. All money fields are DKK, all
energy fields MWh. Money is REAL (period-0 kroner): see engine.py. The
debt_opening / debt_drawdown / debt_interest / debt_principal_repayment /
debt_closing columns are the loan's NOMINAL schedule (what the bank
statement shows); interest, total_debt_service and
debt_principal_repayment_real are the same payments deflated to real.

Deliberately a flat dataclass with plain fields rather than a nested
structure — the point of this scaffold is that every line in the Excel
"Cash Flow and Financing" sheet maps to exactly one named attribute here.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from typing import List, Optional

import pandas as pd


@dataclass
class Period:
    period: int
    is_investment_period: bool
    is_operating: bool
    contract_active: bool

    # Energy (None where the heat pump is not yet operating)
    useful_heat_mwh: Optional[float] = None
    electricity_consumption_mwh: Optional[float] = None
    baseline_fuel_consumption_mwh: Optional[float] = None
    electricity_price: Optional[float] = None
    baseline_fuel_price: Optional[float] = None

    # Shared-savings
    baseline_comparable_cost: Optional[float] = None
    customer_heat_pump_cost_before_fee: Optional[float] = None
    savings_before_fee: Optional[float] = None
    customer_net_saving: Optional[float] = None

    # Operating P&L (levered)
    provider_service_revenue: float = 0.0
    provider_paid_operating_costs: float = 0.0
    corporate_overhead: float = 0.0
    payroll: float = 0.0
    ebitda: float = 0.0
    depreciation: float = 0.0
    interest: float = 0.0
    taxable_profit: float = 0.0
    tax: float = 0.0
    net_income: float = 0.0

    # Unlevered (project) view, used for project NPV/IRR
    unlevered_taxable_profit: float = 0.0
    unlevered_tax: float = 0.0              # pre-grant view
    unlevered_tax_post_grant: float = 0.0   # post-grant view (grant tax effect included)
    unlevered_cash_flow_pre_grant: float = 0.0
    unlevered_cash_flow_post_grant: float = 0.0

    # Capex / working capital
    capex: float = 0.0
    working_capital_change: float = 0.0
    working_capital_release: float = 0.0   # funded WC + reserve released at disposal (real)
    residual_value: float = 0.0            # sale / hand-over value at disposal (real)

    # Funding cash movements
    grant_cash_receipt: float = 0.0
    equity_cash_movement: float = 0.0

    # Debt schedule passthrough
    debt_opening: float = 0.0
    debt_drawdown: float = 0.0
    debt_interest: float = 0.0
    debt_principal_repayment: float = 0.0
    debt_closing: float = 0.0
    total_debt_service: float = 0.0             # REAL (deflated) interest + principal
    debt_principal_repayment_real: float = 0.0  # debt_* balance columns are NOMINAL (bank statement)

    # Cash roll-forward
    opening_cash: float = 0.0
    closing_cash: float = 0.0

    # Debt-service metrics
    cfads: float = 0.0
    dscr: Optional[float] = None
    deflator: float = 1.0   # 1 / (1 + inflation)^period


def periods_to_dataframe(periods: List[Period]) -> pd.DataFrame:
    cols = [f.name for f in fields(Period)]
    return pd.DataFrame([asdict(p) for p in periods], columns=cols).set_index("period")
