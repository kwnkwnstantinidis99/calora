"""Grant-rate scenarios (40-60%) for the default large case.

For each grant rate, and for both repayment methods (equal_principal
and sculpted), the loan is re-sized (funding_gap.close_gap_with_loan)
so the funding gap closes; contingency funded by the loan
(grant_covers_contingency=0), grace 0, equal-principal, 10-year tenor.
corporate_overhead uses the same 100k DKK placeholder as the draft run.
Writes grant_scenarios_capex25.json next to this script's repo root.
"""
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from heatpump_model.default_inputs import build_default_inputs
from heatpump_model.engine import run_projection
from heatpump_model.funding_gap import close_gap_with_loan

base = build_default_inputs().with_overrides({"corporate_overhead": 100000.0, "grant_expected": 1})
out = []
for method in ("equal_principal", "sculpted"):
  for rate in (0.40, 0.45, 0.50, 0.55, 0.60):
    i = base.with_overrides({"grant_rate": rate, "loan_repayment_method": method})
    loan = round(close_gap_with_loan(i).needed_loan_amount, -3) + 1000
    r = run_projection(i.with_overrides({"loan_amount": loan}))
    out.append(dict(
        method=method, grant_rate=rate, warnings=[w for w in r.warnings if "urplus" not in w], grant=r.funding.grant_receipt, loan=loan, gap=r.funding.funding_gap,
        requirement=r.funding.funding_requirement,
        min_dscr=r.min_dscr, min_dscr_period=r.min_dscr_period, whole_dscr=r.whole_period_dscr,
        breaches=r.covenant_breach_periods, min_cash=r.min_cash_balance,
        npv=r.project_npv_post_grant, irr=r.project_irr_post_grant.value,
        dscr=[p.dscr for p in r.periods], cash=[p.closing_cash for p in r.periods],
        ds=[p.total_debt_service for p in r.periods], cfads=[p.cfads for p in r.periods],
        principal=[p.debt_principal_repayment for p in r.periods],
        interest=[p.debt_interest for p in r.periods],
        debt_closing=[p.debt_closing for p in r.periods]))
Path("grant_scenarios_capex25.json").write_text(json.dumps(out, indent=1))
for o in out:
    print(f"{o['method'][:6]} {o['grant_rate']:.0%} grant {o['grant']/1e6:5.2f} loan {o['loan']/1e6:5.2f} gap {o['gap']/1e3:6.1f}k | "
          f"minDSCR {o['min_dscr']:.2f} (p{o['min_dscr_period']}) whole {o['whole_dscr']:.2f} breaches {o['breaches']} | "
          f"minCash {o['min_cash']/1e6:5.2f} | NPV {o['npv']/1e6:5.2f} IRR {o['irr']:.1%}")
print("DSCR by period:")
for o in out: print(o['method'][:6], f"{o['grant_rate']:.0%}", [None if d is None else round(d,2) for d in o['dscr']])
for o in out:
    if o['grant_rate']==0.5: print(o['method'],"DS",[round(x/1e6,2) for x in o['ds']],"closing",[round(x/1e6,2) for x in o['debt_closing']],"cash",[round(x/1e6,2) for x in o['cash']])
for o in out:
    if o['warnings']: print(o['method'],o['grant_rate'],o['warnings'])
