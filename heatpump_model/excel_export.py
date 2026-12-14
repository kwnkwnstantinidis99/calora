"""Excel export.

Structure (per the brief, kept compact — five sheets, not one per input
group):
    1. Summary               — headline numbers, funding plan, warnings,
                                charts (funding mix, NPV, IRR)
    2. Inputs                — the full editable input inventory, plus a
                                data-maturity chart (confirmed/estimate/
                                assumption/TBD)
    3. Energy and Savings     — LIVE formulas, linked to the Inputs sheet,
                                plus a revenue/savings-over-time chart
    4. Cash Flow and Financing — the engine's period-by-period projection,
                                plus a cash-balance chart and a DSCR chart
                                with an indicative covenant reference line
    4b. Emissions (CO2)       — computed snapshot from emissions.py (tCO2
                                per year, CO2 saved, abatement cost) + chart
    5. Sensitivity            — a computed snapshot from sensitivity.py,
                                plus a tornado chart and a grant-vs-no-grant
                                comparison chart

Honesty about what is "linked" and what is not:
    - The Inputs sheet is the only sheet meant to be edited. Every input
      value cell has a named range (its input id), used by formulas on
      other sheets.
    - The Energy and Savings sheet is built entirely from LIVE Excel
      formulas referencing those named ranges — edit an input there and
      this sheet recalculates in Excel, no re-export needed. Its chart
      reads from a small "chart data" block that itself is only live
      formulas mirroring the cells above, so the chart also stays current
      without a re-export.
    - The Cash Flow and Financing sheet involves branchy, path-dependent
      logic (debt amortisation with grace/balloon, contract-expiry
      windows, commissioning delay) that this scaffold intentionally does
      NOT reimplement as nested Excel formulas — doing so would trade
      "easy to inspect and extend" for a wall of fragile nested IFs. This
      sheet's period figures are written as VALUES computed by the Python
      engine at export time, in the same row/column layout a formula
      sheet would use, with a handful of simple in-sheet roll-up formulas
      (EBITDA, taxable profit, net income, total debt service, cash
      roll-forward) left live so those additions are still checkable by
      eye. Edit an Inputs cell and re-run the export to refresh this sheet
      and the Summary/Sensitivity sheets — this is stated in the sheet
      header itself, not just in this docstring. Its charts are drawn from
      those exported values, so they refresh on re-export along with
      everything else on the sheet.
    - The Sensitivity sheet is always a computed snapshot (rerunning the
      whole engine per scenario is not something a spreadsheet formula can
      do); it says so in its header. Sensitivity ranges are never invented
      by this module — a variable with no low/high set on its Input is
      skipped rather than guessed, exactly as before; the tornado chart
      only plots variables that had a real range to run.

Missing inputs: if the Inputs sheet's TBD cells are not yet filled in (the
usual starting state, taken from default_inputs.py), the Cash Flow and
Sensitivity sheets cannot be computed. Rather than crash, this module
writes a plain "Not computed — missing required inputs" message listing
exactly what is missing, and still writes the Inputs and (partially, with
Excel #DIV/0!-style errors on blank cells) Energy and Savings sheets, so
the workbook is still useful as a data-collection template.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from openpyxl import Workbook
from openpyxl.chart import BarChart, LineChart, PieChart, Reference
from openpyxl.chart.marker import DataPoint
from openpyxl.chart.shapes import GraphicalProperties
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.workbook.defined_name import DefinedName

from . import sensitivity as sens
from .engine import ProjectionResult, real_discount_rate, run_projection
from .emissions import compute_emissions
from .fuel_price import ENS_GAS_PRICE_KR_PER_GJ, PRICE_REFERENCE_YEAR
from .funding_gap import close_gap_with_grant, close_gap_with_loan
from .schema import InputSet, InputStatus

# ---------------------------------------------------------------------------
# Styling
# ---------------------------------------------------------------------------
HEADER_FILL = PatternFill("solid", fgColor="1F4E5F")
HEADER_FONT = Font(color="FFFFFF", bold=True)
SECTION_FILL = PatternFill("solid", fgColor="DCE6E9")
EDITABLE_FILL = PatternFill("solid", fgColor="FFF6D5")  # pale yellow = editable
CALCULATED_FONT = Font(color="1F4E5F")
WARNING_FONT = Font(color="B00020", bold=True)
NOTE_FONT = Font(italic=True, color="666666", size=9)
STATUS_COLORS = {
    InputStatus.CONFIRMED.value: "2E7D32",
    InputStatus.ESTIMATE.value: "1565C0",
    InputStatus.ASSUMPTION.value: "E65100",
    InputStatus.TBD.value: "B00020",
}
THIN = Side(style="thin", color="CCCCCC")
BOX = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)

# Chart palette — reuses the same semantic colors as the status/warning
# styling above so a chart and the table it summarizes agree with each
# other (e.g. the same orange means "assumption" everywhere in the book).
CHART_TEAL = "1F4E5F"        # primary series / "the real scenario"
CHART_TEAL_LIGHT = "8EA9C1"  # secondary/contrast series (e.g. "pre-grant")
CHART_BLUE = "1565C0"
CHART_GREEN = "2E7D32"       # good / surplus / confirmed
CHART_ORANGE = "E65100"      # assumption / reference line
CHART_RED = "B00020"         # bad / shortfall / below covenant


def _header_row(ws, row: int, labels: List[str], start_col: int = 1) -> None:
    for i, label in enumerate(labels):
        c = ws.cell(row=row, column=start_col + i, value=label)
        c.fill = HEADER_FILL
        c.font = HEADER_FONT
        c.alignment = Alignment(horizontal="center")


def _autosize(ws, widths: Dict[str, float]) -> None:
    for col, width in widths.items():
        ws.column_dimensions[col].width = width


def _style_line_series(series, color: str, dashed: bool = False, with_marker: bool = True) -> None:
    series.graphicalProperties.line.solidFill = color
    if dashed:
        series.graphicalProperties.line.dashStyle = "dash"
    series.smooth = False
    if with_marker:
        series.marker.symbol = "circle"
        series.marker.size = 6
    else:
        series.marker.symbol = "none"


def _color_points(series, colors_by_index: Dict[int, str]) -> None:
    """Color individual bars/wedges of a series by category index — used so
    e.g. a funding-gap bar or a below-covenant DSCR bar stands out instead of
    matching the rest of the series."""
    series.data_points = [
        DataPoint(idx=idx, spPr=GraphicalProperties(solidFill=color))
        for idx, color in colors_by_index.items()
    ]


# ---------------------------------------------------------------------------
# Inputs sheet
# ---------------------------------------------------------------------------
def _write_inputs_sheet(wb: Workbook, inputs: InputSet) -> Dict[str, str]:
    ws = wb.create_sheet("Inputs")
    ws.sheet_view.showGridLines = False

    cols = ["ID", "Label", "Group", "Value", "Unit", "Source", "Reference year",
            "Status", "Low", "High", "Notes"]
    _header_row(ws, 1, cols)
    _autosize(ws, {"A": 32, "B": 46, "C": 26, "D": 16, "E": 16, "F": 26, "G": 14,
                    "H": 12, "I": 12, "J": 12, "K": 50})

    refs: Dict[str, str] = {}
    row = 2
    current_group = None
    for inp in inputs:
        if inp.group.value != current_group:
            current_group = inp.group.value
            gcell = ws.cell(row=row, column=1, value=current_group)
            gcell.fill = SECTION_FILL
            gcell.font = Font(bold=True)
            ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=len(cols))
            row += 1

        ws.cell(row=row, column=1, value=inp.id)
        ws.cell(row=row, column=2, value=inp.label)
        ws.cell(row=row, column=3, value=inp.group.value)

        value_cell = ws.cell(row=row, column=4, value=inp.value)
        value_cell.fill = EDITABLE_FILL
        value_cell.border = BOX
        if isinstance(inp.value, (int, float)):
            value_cell.number_format = "#,##0.00"

        ws.cell(row=row, column=5, value=inp.unit)
        ws.cell(row=row, column=6, value=inp.source)
        ws.cell(row=row, column=7, value=inp.reference_year)

        status_cell = ws.cell(row=row, column=8, value=inp.status.value)
        status_cell.font = Font(color=STATUS_COLORS.get(inp.status.value, "000000"), bold=True)

        ws.cell(row=row, column=9, value=inp.low)
        ws.cell(row=row, column=10, value=inp.high)
        note_cell = ws.cell(row=row, column=11, value=inp.notes)
        note_cell.font = NOTE_FONT
        note_cell.alignment = Alignment(wrap_text=True)

        cell_ref = f"Inputs!$D${row}"
        refs[inp.id] = cell_ref
        try:
            wb.defined_names[inp.id] = DefinedName(inp.id, attr_text=cell_ref)
        except Exception:
            pass  # if an id somehow isn't a legal Excel name, formulas fall back to the raw ref

        row += 1

    ws.freeze_panes = "A2"
    legend = ws.cell(row=row + 1, column=1,
                      value="Yellow cells (Value column) are editable inputs. "
                            "Everything else on other sheets is calculated.")
    legend.font = NOTE_FONT

    # ---- Data-maturity chart -------------------------------------------
    # A quick "how much of this is real vs. assumed" visual — useful in a
    # room where the question "which of these numbers do you actually have
    # confirmed?" is going to come up. Placed well clear of the input table
    # (which can run to 40+ columns wide isn't the risk here, but K is the
    # last used column, so start well past it).
    status_order = [InputStatus.CONFIRMED.value, InputStatus.ESTIMATE.value,
                     InputStatus.ASSUMPTION.value, InputStatus.TBD.value]
    counts = inputs.status_counts()
    chart_data_col = 14  # N
    chart_data_row0 = 2
    ws.cell(row=chart_data_row0 - 1, column=chart_data_col, value="Data maturity (chart data)").font = Font(bold=True)
    for i, status in enumerate(status_order):
        ws.cell(row=chart_data_row0 + i, column=chart_data_col, value=status.capitalize())
        ws.cell(row=chart_data_row0 + i, column=chart_data_col + 1, value=counts.get(status, 0))

    pie = PieChart()
    pie.title = f"Input data maturity ({len(inputs)} inputs total)"
    data = Reference(ws, min_col=chart_data_col + 1, min_row=chart_data_row0,
                      max_row=chart_data_row0 + len(status_order) - 1)
    cats = Reference(ws, min_col=chart_data_col, min_row=chart_data_row0,
                      max_row=chart_data_row0 + len(status_order) - 1)
    pie.add_data(data, titles_from_data=False)
    pie.set_categories(cats)
    _color_points(pie.series[0], {i: STATUS_COLORS[s] for i, s in enumerate(status_order)})
    pie.height = 8
    pie.width = 12
    ws.add_chart(pie, f"{get_column_letter(chart_data_col + 3)}2")

    return refs


# ---------------------------------------------------------------------------
# Energy and Savings sheet — live formulas
# ---------------------------------------------------------------------------
def _write_energy_savings_sheet(wb: Workbook, horizon: int) -> None:
    ws = wb.create_sheet("Energy and Savings")
    ws.sheet_view.showGridLines = False

    ws.cell(row=1, column=1, value="Period").fill = HEADER_FILL
    ws.cell(row=1, column=1).font = HEADER_FONT
    for n in range(horizon + 1):
        c = ws.cell(row=1, column=2 + n, value=n)  # numeric, not text — used in formulas below
        c.fill = HEADER_FILL
        c.font = HEADER_FONT
        c.alignment = Alignment(horizontal="center")

    rows = [
        ("Useful heat (MWhth)", "useful_heat"),
        ("Electricity consumption (MWhe)", "electricity"),
        ("Baseline fuel consumption (MWhfuel)", "baseline_fuel"),
        ("Electricity price (DKK/MWhe)", "elec_price"),
        ("Calendar year", "cal_year"),
        ("Gas commodity (DKK/MWhfuel)", "gas_commodity"),
        ("Net CO2 tax in gas price (DKK/MWhfuel)", "gas_co2"),
        ("ETS2 in gas price (DKK/MWhfuel)", "gas_ets2"),
        ("Baseline fuel price (DKK/MWhfuel)", "fuel_price"),
        ("Baseline comparable cost (DKK)", "baseline_cost"),
        ("Customer heat-pump cost before fee (DKK)", "customer_cost"),
        ("Savings before fee (DKK)", "savings_before_fee"),
        ("Provider revenue (DKK)", "provider_revenue"),
        ("Customer net saving (DKK)", "customer_net_saving"),
        ("Contract active? (1/0)", "contract_active"),
    ]
    row_of = {}
    for i, (label, key) in enumerate(rows):
        r = i + 2
        ws.cell(row=r, column=1, value=label)
        row_of[key] = r

    col_letters = {n: get_column_letter(n + 2) for n in range(horizon + 1)}  # period n -> column

    # Energistyrelsen gas price shape (fuel_price.py), written as a small
    # lookup table below the chart so the ens_projection path is live too.
    ens_top = len(rows) + 30
    ws.cell(row=ens_top - 1, column=1, value="Energistyrelsen gas price projection, Table 8 "
            "(kr./GJ, 2025 prices) -- used for gas_price_path = ens_projection").font = NOTE_FONT
    ens_years = sorted(ENS_GAS_PRICE_KR_PER_GJ)
    for k, y in enumerate(ens_years):
        ws.cell(row=ens_top + k, column=1, value=y)
        ws.cell(row=ens_top + k, column=2, value=ENS_GAS_PRICE_KR_PER_GJ[y])
    ens_bottom = ens_top + len(ens_years) - 1
    ens_rng_year = f"$A${ens_top}:$A${ens_bottom}"
    ens_rng_val = f"$B${ens_top}:$B${ens_bottom}"
    ens_first, ens_last = ens_years[0], ens_years[-1]
    ens_base = f"$B${ens_top + ens_years.index(PRICE_REFERENCE_YEAR)}"

    for n in range(horizon + 1):
        col = col_letters[n]
        if n == 0:
            for key in row_of:
                ws[f"{col}{row_of[key]}"] = "n/a (investment period)"
            continue

        prev_col = col_letters[n - 1]

        # ROUNDUP(...,0) matches the Python engine's math.ceil() rounding of a
        # month-based delay up to whole years.
        ws[f"{col}{row_of['contract_active']}"] = (
            f"=IF(AND({col}$1-ROUNDUP(commissioning_delay_months/12,0)>=1,"
            f"{col}$1-ROUNDUP(commissioning_delay_months/12,0)<=contract_duration_years),1,0)"
        )

        ws[f"{col}{row_of['useful_heat']}"] = "=thermal_capacity_kw*equivalent_full_load_hours/1000"
        ws[f"{col}{row_of['electricity']}"] = f"={col}{row_of['useful_heat']}/system_cop"
        ws[f"{col}{row_of['baseline_fuel']}"] = f"={col}{row_of['useful_heat']}/baseline_heating_efficiency"

        # Escalated from the first OPERATING year, exactly like engine.py
        # (period n's operating index = n - commissioning delay in years).
        ws[f"{col}{row_of['elec_price']}"] = (
            f"=electricity_price*(1+electricity_price_escalation)"
            f"^({col}$1-ROUNDUP(commissioning_delay_months/12,0)-1)")

        # Gas price = commodity + net CO2 tax + ETS2 (same logic as fuel_price.py).
        yr = f"{col}{row_of['cal_year']}"
        opi = f"({col}$1-ROUNDUP(commissioning_delay_months/12,0))"
        ws[yr] = f"=period0_calendar_year+{col}$1"
        ens = (f"INDEX({ens_rng_val},MATCH(MIN(MAX({yr},{ens_first}),{ens_last}),{ens_rng_year},0))"
               f"/{ens_base}")
        ws[f"{col}{row_of['gas_commodity']}"] = (
            f"=(baseline_fuel_price-co2_tax_net_2025)*"
            f"IF(gas_price_path=\"ens_projection\",{ens},"
            f"IF(gas_price_path=\"historical_trend\",(1+gas_price_historical_real_escalation)^({yr}-{PRICE_REFERENCE_YEAR}),"
            f"(1+fuel_price_escalation)^({opi}-1)))"
        )
        ws[f"{col}{row_of['gas_co2']}"] = (
            f"=IF(gas_price_co2_tax_path=1,IF({yr}<=2025,co2_tax_net_2025,IF({yr}>=2030,co2_tax_net_2030,"
            f"co2_tax_net_2025+(co2_tax_net_2030-co2_tax_net_2025)*({yr}-2025)/5)),co2_tax_net_2025)"
        )
        ws[f"{col}{row_of['gas_ets2']}"] = (
            f"=IF(AND(ets2_carbon_price>0,{yr}>=ets2_start_year),ets2_carbon_price*baseline_fuel_emission_factor,0)"
        )
        ws[f"{col}{row_of['fuel_price']}"] = (
            f"={col}{row_of['gas_commodity']}+{col}{row_of['gas_co2']}+{col}{row_of['gas_ets2']}"
        )

        ws[f"{col}{row_of['baseline_cost']}"] = (
            f"={col}{row_of['baseline_fuel']}*{col}{row_of['fuel_price']}"
            f"+genuinely_avoidable_baseline_nonfuel_costs"
        )
        ws[f"{col}{row_of['customer_cost']}"] = (
            f"={col}{row_of['electricity']}*{col}{row_of['elec_price']}"
            f"+additional_customer_fixed_electricity_charges+customer_paid_heat_pump_opex"
        )
        ws[f"{col}{row_of['savings_before_fee']}"] = (
            f"={col}{row_of['baseline_cost']}-{col}{row_of['customer_cost']}"
        )
        ws[f"{col}{row_of['provider_revenue']}"] = (
            f"=IF({col}{row_of['contract_active']}=0,0,"
            f"IF({col}$1-ROUNDUP(commissioning_delay_months/12,0)<=savings_share_tier1_years,"
            f"savings_share_tier1,savings_share_tier2)*IF(zero_fee_on_negative_savings=1,"
            f"MAX({col}{row_of['savings_before_fee']},0),{col}{row_of['savings_before_fee']}))"
        )
        ws[f"{col}{row_of['customer_net_saving']}"] = (
            f"={col}{row_of['savings_before_fee']}-{col}{row_of['provider_revenue']}"
        )

    _autosize(ws, {"A": 40, **{col_letters[n]: 13 for n in range(horizon + 1)}})
    ws.freeze_panes = "B2"
    note = ws.cell(row=len(rows) + 4, column=1,
                    value="All cells on this sheet are live Excel formulas linked to the "
                          "Inputs sheet — edit an input value and this sheet recalculates.")
    note.font = NOTE_FONT

    # ---- Chart data block (also live) + chart --------------------------
    # A chart series must be a contiguous range, and column B here is
    # period 0 ("n/a (investment period)" — text, not a number), so a
    # direct reference into the table above would mix text into the
    # series. Instead this mirrors the two revenue/savings rows into a
    # small contiguous block covering periods 1..horizon only, via plain
    # cell-reference formulas — still live, still recalculates on an
    # input edit, just laid out the way a chart needs it.
    chart_note_row = len(rows) + 6
    chart_header_row = chart_note_row + 1
    chart_rev_row = chart_header_row + 1
    chart_saving_row = chart_header_row + 2

    note2 = ws.cell(row=chart_note_row, column=1,
                     value="Chart data (mirrors the live cells above, periods 1+ only):")
    note2.font = NOTE_FONT
    ws.cell(row=chart_header_row, column=1, value="Period")
    ws.cell(row=chart_rev_row, column=1, value="Provider revenue (DKK)")
    ws.cell(row=chart_saving_row, column=1, value="Customer net saving (DKK)")
    for n in range(1, horizon + 1):
        src_col = col_letters[n]
        dst_col = get_column_letter(1 + n)  # period 1 -> col B, period 2 -> col C, ...
        ws.cell(row=chart_header_row, column=1 + n, value=n)
        ws[f"{dst_col}{chart_rev_row}"] = f"={src_col}{row_of['provider_revenue']}"
        ws[f"{dst_col}{chart_saving_row}"] = f"={src_col}{row_of['customer_net_saving']}"

    if horizon >= 1:
        chart = LineChart()
        chart.title = "Provider revenue vs. customer net saving, by period"
        chart.y_axis.title = "DKK"
        chart.x_axis.title = "Period"
        last_col = 1 + horizon
        data = Reference(ws, min_col=1, max_col=last_col, min_row=chart_rev_row, max_row=chart_saving_row)
        cats = Reference(ws, min_col=2, max_col=last_col, min_row=chart_header_row, max_row=chart_header_row)
        chart.add_data(data, titles_from_data=True, from_rows=True)
        chart.set_categories(cats)
        _style_line_series(chart.series[0], CHART_TEAL)
        _style_line_series(chart.series[1], CHART_GREEN)
        chart.height = 9
        chart.width = 22
        ws.add_chart(chart, f"A{chart_saving_row + 2}")


# ---------------------------------------------------------------------------
# Cash Flow and Financing sheet — Python-computed values, laid out as a table
# ---------------------------------------------------------------------------
_CASHFLOW_ROWS = [
    ("Provider service revenue", "provider_service_revenue", False),
    ("Provider-paid operating costs", "provider_paid_operating_costs", False),
    ("Corporate overhead", "corporate_overhead", False),
    ("Payroll", "payroll", False),
    ("EBITDA", "ebitda", True),
    ("Depreciation", "depreciation", False),
    ("Interest", "interest", False),
    ("Taxable profit", "taxable_profit", True),
    ("Tax", "tax", False),
    ("Net income", "net_income", True),
    ("Working-capital change", "working_capital_change", False),
    ("Working capital + reserve released", "working_capital_release", False),
    ("Residual value at contract end", "residual_value", False),
    ("Capex (major replacements)", "capex", False),
    ("Grant cash receipt", "grant_cash_receipt", False),
    ("Equity cash movement", "equity_cash_movement", False),
    ("Debt: opening balance (nominal)", "debt_opening", False),
    ("Debt: drawdown (nominal)", "debt_drawdown", False),
    ("Debt: interest (nominal)", "debt_interest", False),
    ("Debt: principal repayment (nominal)", "debt_principal_repayment", False),
    ("Debt: closing balance (nominal)", "debt_closing", False),
    ("Debt: principal repayment (real)", "debt_principal_repayment_real", False),
    ("Total debt service (real)", "total_debt_service", True),
    ("Opening cash", "opening_cash", False),
    ("Closing cash", "closing_cash", True),
    ("CFADS", "cfads", True),
    ("DSCR", "dscr", False),
]

DSCR_COVENANT_REFERENCE = 1.20  # indicative only — confirm the real covenant with the lender


def _write_cashflow_sheet(wb: Workbook, result: Optional[ProjectionResult]) -> None:
    ws = wb.create_sheet("Cash Flow and Financing")
    ws.sheet_view.showGridLines = False

    header = ws.cell(row=1, column=1,
                      value="Values on this sheet are computed by the Python engine at export "
                            "time (not live Excel formulas) — see the module docstring. "
                            "Re-run the export after changing an input to refresh this sheet.")
    header.font = NOTE_FONT
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=6)

    if result is None or result.errors:
        msg = ws.cell(row=3, column=1, value="Not computed — missing required inputs:")
        msg.font = WARNING_FONT
        for i, err in enumerate(result.errors if result else []):
            ws.cell(row=4 + i, column=1, value=f"  - {err}")
        return

    period_header_row = 3
    _header_row(ws, period_header_row, ["Period"] + [str(p.period) for p in result.periods])
    row_of_key: Dict[str, int] = {}
    for i, (label, key, is_bold) in enumerate(_CASHFLOW_ROWS):
        r = 4 + i
        row_of_key[key] = r
        lc = ws.cell(row=r, column=1, value=label)
        if is_bold:
            lc.font = Font(bold=True)
        for j, p in enumerate(result.periods):
            val = getattr(p, key)
            cell = ws.cell(row=r, column=2 + j, value=val)
            if is_bold:
                cell.font = Font(bold=True)
            if key == "dscr" and val is not None:
                cell.number_format = "0.00"
            elif isinstance(val, (int, float)):
                cell.number_format = "#,##0"

    _autosize(ws, {"A": 34})
    n_periods = len(result.periods)
    last_col = 2 + n_periods - 1
    for j in range(n_periods):
        ws.column_dimensions[get_column_letter(2 + j)].width = 13
    ws.freeze_panes = "B4"

    # ---- Extra row: an indicative DSCR covenant reference, used only to
    # draw a flat comparison line on the DSCR chart below. This is NOT one
    # of the engine's outputs — it is a display convenience, clearly
    # labeled as indicative, and only populated for periods that actually
    # carry debt service (matching where the engine reports a real DSCR).
    covenant_row = 4 + len(_CASHFLOW_ROWS)
    lbl = ws.cell(row=covenant_row, column=1, value="DSCR covenant (indicative 1.20x)")
    lbl.font = NOTE_FONT
    for j, p in enumerate(result.periods):
        if p.total_debt_service and p.total_debt_service > 0 and p.is_operating:
            cell = ws.cell(row=covenant_row, column=2 + j, value=DSCR_COVENANT_REFERENCE)
            cell.number_format = "0.00"
    note2 = ws.cell(row=covenant_row + 1, column=1,
                     value="Covenant level above is indicative only — confirm the lender's actual "
                           "DSCR covenant before presenting this chart externally.")
    note2.font = NOTE_FONT

    # ---- Charts ----------------------------------------------------------
    chart_anchor_row = covenant_row + 3

    cash_chart = LineChart()
    cash_min = result.min_cash_balance
    cash_min_txt = f"{cash_min:,.0f} DKK in period {result.min_cash_balance_period}" if cash_min is not None else "n/a"
    cash_chart.title = f"Cash balance by period (minimum: {cash_min_txt})"
    cash_chart.y_axis.title = "DKK"
    cash_chart.x_axis.title = "Period"
    cash_data = Reference(ws, min_col=1, max_col=last_col,
                           min_row=row_of_key["closing_cash"], max_row=row_of_key["closing_cash"])
    cash_cats = Reference(ws, min_col=2, max_col=last_col,
                           min_row=period_header_row, max_row=period_header_row)
    cash_chart.add_data(cash_data, titles_from_data=True, from_rows=True)
    cash_chart.set_categories(cash_cats)
    _style_line_series(cash_chart.series[0], CHART_TEAL)
    cash_chart.height = 9
    cash_chart.width = 22
    ws.add_chart(cash_chart, f"A{chart_anchor_row}")

    dscr_bar = BarChart()
    dscr_bar.type = "col"
    if result.whole_period_dscr is not None and result.min_dscr is not None:
        dscr_bar.title = (f"DSCR by period — whole-period {result.whole_period_dscr:.2f}x, "
                           f"minimum {result.min_dscr:.2f}x (period {result.min_dscr_period})")
    else:
        dscr_bar.title = "DSCR by period"
    dscr_bar.y_axis.title = "DSCR (x)"
    dscr_bar.x_axis.title = "Period"
    dscr_data = Reference(ws, min_col=1, max_col=last_col,
                           min_row=row_of_key["dscr"], max_row=row_of_key["dscr"])
    dscr_bar.add_data(dscr_data, titles_from_data=True, from_rows=True)
    dscr_bar.set_categories(cash_cats)
    dscr_series = dscr_bar.series[0]
    dscr_series.graphicalProperties.solidFill = CHART_TEAL
    below_covenant = {
        j: CHART_RED for j, p in enumerate(result.periods)
        if p.dscr is not None and p.dscr < DSCR_COVENANT_REFERENCE
    }
    if below_covenant:
        _color_points(dscr_series, below_covenant)

    covenant_line = LineChart()
    covenant_data = Reference(ws, min_col=1, max_col=last_col, min_row=covenant_row, max_row=covenant_row)
    covenant_line.add_data(covenant_data, titles_from_data=True, from_rows=True)
    covenant_line.set_categories(cash_cats)
    covenant_line.y_axis.axId = 200
    _style_line_series(covenant_line.series[0], CHART_ORANGE, dashed=True, with_marker=False)
    dscr_bar.y_axis.crosses = "max"
    dscr_bar += covenant_line
    dscr_bar.height = 9
    dscr_bar.width = 22
    ws.add_chart(dscr_bar, f"A{chart_anchor_row + 20}")


# ---------------------------------------------------------------------------
# Emissions sheet (added 2026-10-01)
# ---------------------------------------------------------------------------
_EMISSIONS_ROWS = [
    # (label, attribute on EmissionsPeriod, number format, scale)
    ("Calendar year", "calendar_year", "0", 1),
    ("Grid emission factor (g CO2e/kWh)", "grid_emission_factor_t_per_mwh", "0.0", 1000),
    ("Baseline emissions -- gas boiler (tCO2)", "baseline_emissions_t", "#,##0", 1),
    ("Heat pump emissions -- electricity (tCO2)", "heat_pump_emissions_t", "#,##0", 1),
    ("CO2 saved (tCO2)", None, "#,##0", 1),  # live formula: baseline - heat pump
    ("Extra cost vs baseline (DKK; negative = cheaper)", "extra_cost_vs_baseline", "#,##0", 1),
    ("CO2 tax avoided (DKK, informational)", "avoided_co2_tax", "#,##0", 1),
]


def _write_emissions_sheet(wb: Workbook, inputs: InputSet, result: Optional[ProjectionResult]) -> None:
    ws = wb.create_sheet("Emissions (CO2)")
    ws.sheet_view.showGridLines = False

    header = ws.cell(row=1, column=1,
                      value="Values on this sheet are computed by emissions.py at export time "
                            "(not live Excel formulas, except the CO2-saved row and the totals). "
                            "Re-run the export after changing an input to refresh this sheet.")
    header.font = NOTE_FONT
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=8)

    if result is None or result.errors:
        ws.cell(row=3, column=1, value="Not computed -- the projection did not run.").font = WARNING_FONT
        return
    em = compute_emissions(inputs, result)
    if em.errors:
        ws.cell(row=3, column=1, value="Not computed:").font = WARNING_FONT
        for i, err in enumerate(em.errors):
            ws.cell(row=4 + i, column=1, value=f"  - {err}")
        return

    period_header_row = 3
    _header_row(ws, period_header_row, ["Period"] + [str(r.period) for r in em.periods])
    first_col, last_col = 2, 1 + len(em.periods)
    row_of: Dict[str, int] = {}
    for i, (label, attr, fmt, scale) in enumerate(_EMISSIONS_ROWS):
        r = 4 + i
        row_of[label] = r
        lc = ws.cell(row=r, column=1, value=label)
        if attr is None:
            lc.font = Font(bold=True)
        for j, ep in enumerate(em.periods):
            col = first_col + j
            if attr is None:
                L = get_column_letter(col)
                b = row_of["Baseline emissions -- gas boiler (tCO2)"]
                h = row_of["Heat pump emissions -- electricity (tCO2)"]
                cell = ws.cell(row=r, column=col, value=f"={L}{b}-{L}{h}")
                cell.font = Font(bold=True)
            else:
                cell = ws.cell(row=r, column=col, value=getattr(ep, attr) * scale)
            cell.number_format = fmt

    _autosize(ws, {"A": 46})
    for j in range(len(em.periods)):
        ws.column_dimensions[get_column_letter(first_col + j)].width = 12
    ws.freeze_panes = "B4"

    # ---- Headline block ----------------------------------------------------
    row = 4 + len(_EMISSIONS_ROWS) + 2
    ws.cell(row=row, column=1, value="Headline").font = Font(bold=True)
    row += 1
    fl, ll = get_column_letter(first_col), get_column_letter(last_col)
    saved_r = row_of["CO2 saved (tCO2)"]
    base_r = row_of["Baseline emissions -- gas boiler (tCO2)"]
    tax_r = row_of["CO2 tax avoided (DKK, informational)"]

    def kv(label, value, fmt, note=None):
        nonlocal row
        ws.cell(row=row, column=1, value=label)
        c = ws.cell(row=row, column=2, value=value)
        c.number_format = fmt
        c.font = Font(bold=True)
        if note:
            ws.cell(row=row, column=3, value=note).font = NOTE_FONT
        row += 1

    kv("CO2 saved, first operating year (tCO2)", f"={fl}{saved_r}", "#,##0")
    kv("CO2 saved, whole horizon (tCO2)", f"=SUM({fl}{saved_r}:{ll}{saved_r})", "#,##0")
    kv("Reduction vs baseline", f"=SUM({fl}{saved_r}:{ll}{saved_r})/SUM({fl}{base_r}:{ll}{base_r})", "0%")
    kv("Abatement cost, levelised (DKK/tCO2)", em.abatement_cost_dkk_per_t, "#,##0",
       "NPV(extra cost incl. investment) / NPV(tCO2 saved). Negative = cuts CO2 AND saves money.")
    kv("CO2 tax avoided, whole horizon (DKK)", f"=SUM({fl}{tax_r}:{ll}{tax_r})", "#,##0",
       "Informational -- already inside baseline_fuel_price, never added to the cash flow.")
    row += 1
    ws.cell(row=row, column=1, value="Method notes").font = Font(bold=True)
    row += 1
    for n in em.notes:
        c = ws.cell(row=row, column=1, value=f"- {n}")
        c.font = NOTE_FONT
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=8)
        row += 1

    # ---- Chart: baseline vs heat-pump emissions by year ------------------
    chart = BarChart()
    chart.type = "col"
    chart.grouping = "clustered"
    total_saved = em.total_co2_saved_t or 0.0
    chart.title = f"Annual emissions: gas baseline vs heat pump ({total_saved:,.0f} tCO2 saved in total)"
    chart.y_axis.title = "tCO2 per year"
    chart.x_axis.title = "Calendar year"
    data = Reference(ws, min_col=1, max_col=last_col, min_row=base_r, max_row=base_r + 1)
    cats = Reference(ws, min_col=first_col, max_col=last_col,
                     min_row=row_of["Calendar year"], max_row=row_of["Calendar year"])
    chart.add_data(data, titles_from_data=True, from_rows=True)
    chart.set_categories(cats)
    chart.series[0].graphicalProperties.solidFill = CHART_ORANGE
    chart.series[1].graphicalProperties.solidFill = CHART_GREEN
    chart.height = 9
    chart.width = 22
    ws.add_chart(chart, f"A{row + 2}")


# ---------------------------------------------------------------------------
# Gas Price Scenarios sheet (added 2026-10-01)
# ---------------------------------------------------------------------------
GAS_PRICE_SCENARIOS = [
    ("CO2 tax frozen at 2025 (model before 1/10)", {"gas_price_path": "constant_rate", "gas_price_co2_tax_path": 0, "ets2_carbon_price": 0.0}),
    ("BASE: flat commodity + legislated CO2-tax step-up", {"gas_price_path": "constant_rate", "gas_price_co2_tax_path": 1, "ets2_carbon_price": 0.0}),
    ("Energistyrelsen projection + CO2 tax", {"gas_price_path": "ens_projection", "gas_price_co2_tax_path": 1, "ets2_carbon_price": 0.0}),
    ("Historical trend (Eurostat 2015-25, real) + CO2 tax", {"gas_price_path": "historical_trend", "gas_price_co2_tax_path": 1, "ets2_carbon_price": 0.0}),
    ("BASE + ETS2 at 336 DKK/t from ets2_start_year", {"gas_price_path": "constant_rate", "gas_price_co2_tax_path": 1, "ets2_carbon_price": 336.0}),
]


def _write_gas_scenarios_sheet(wb: Workbook, inputs: InputSet) -> None:
    ws = wb.create_sheet("Gas Price Scenarios")
    ws.sheet_view.showGridLines = False
    note = ws.cell(row=1, column=1,
                   value="Computed snapshot: each row reruns the full engine with only the gas-price "
                         "inputs changed (fuel_price.py). Everything else, including the loan, is held "
                         "at the current inputs. Re-run the export to refresh.")
    note.font = NOTE_FONT
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=10)
    if "gas_price_path" not in inputs:
        ws.cell(row=3, column=1, value="Input set has no gas-price-path inputs.").font = WARNING_FONT
        return

    runs = []
    for label, ov in GAS_PRICE_SCENARIOS:
        case = inputs.with_overrides(ov)
        res = run_projection(case)
        if res.errors:
            ws.cell(row=3, column=1, value="Not computed -- missing required inputs.").font = WARNING_FONT
            return
        runs.append((label, res, compute_emissions(case, res)))

    year0 = int(round(inputs.require("period0_calendar_year")))
    op_periods = [p.period for p in runs[0][1].periods if p.is_operating]

    headers = ["Scenario", "Revenue to the provider (DKK)", "Project NPV post-grant (DKK)",
               "Project IRR post-grant", "Min DSCR", "Abatement cost (DKK/tCO2)"]
    _header_row(ws, 3, headers)
    for i, (label, res, em) in enumerate(runs):
        r = 4 + i
        bold = label.startswith("BASE:")
        vals = [label, sum(p.provider_service_revenue for p in res.periods),
                res.project_npv_post_grant, res.project_irr_post_grant.value, res.min_dscr,
                em.abatement_cost_dkk_per_t if not em.errors else None]
        fmts = [None, "#,##0", "#,##0", "0.0%", "0.00", "#,##0"]
        for j, (v, f) in enumerate(zip(vals, fmts)):
            c = ws.cell(row=r, column=1 + j, value=v)
            if f:
                c.number_format = f
            if bold:
                c.font = Font(bold=True)

    # Gas price by calendar year, one row per scenario (chart source)
    top = 4 + len(runs) + 2
    ws.cell(row=top - 1, column=1, value="Gas price paid by the customer (DKK/MWh fuel), by year").font = Font(bold=True)
    _header_row(ws, top, ["Scenario"] + [str(year0 + n) for n in op_periods])
    for i, (label, res, _) in enumerate(runs):
        ws.cell(row=top + 1 + i, column=1, value=label)
        by_period = {p.period: p for p in res.periods}
        for j, n in enumerate(op_periods):
            c = ws.cell(row=top + 1 + i, column=2 + j, value=by_period[n].baseline_fuel_price)
            c.number_format = "#,##0"

    _autosize(ws, {"A": 52, "B": 20, "C": 20, "D": 14, "E": 10, "F": 16})
    for j in range(len(op_periods)):
        col = get_column_letter(2 + j)
        if ws.column_dimensions[col].width is None or ws.column_dimensions[col].width < 10:
            ws.column_dimensions[col].width = 10

    notes_row = top + len(runs) + 2
    for k, txt in enumerate([
        "Gas price = commodity + net CO2 tax + ETS2. Commodity at 2025 = baseline_fuel_price - co2_tax_net_2025.",
        "Energistyrelsen projection: commodity about -27% by 2028 and -32% by 2030 vs 2025, then +36% from 2032 "
        "when the scenario prices grid gas as upgraded biogas -- policy-dependent.",
        "Historical trend: Eurostat 2015-2025, 5.9%/yr nominal, 3.87%/yr real; shaped by the 2021-23 energy crisis.",
        "ETS2: off in the base case -- start date and interaction with the Danish CO2 tax not settled.",
    ]):
        c = ws.cell(row=notes_row + k, column=1, value=f"- {txt}")
        c.font = NOTE_FONT
        ws.merge_cells(start_row=notes_row + k, start_column=1, end_row=notes_row + k, end_column=10)

    chart = LineChart()
    chart.title = "Gas price by scenario (DKK/MWh fuel)"
    chart.y_axis.title = "DKK/MWh"
    chart.x_axis.title = "Year"
    last_col = 1 + len(op_periods)
    data = Reference(ws, min_col=1, max_col=last_col, min_row=top + 1, max_row=top + len(runs))
    cats = Reference(ws, min_col=2, max_col=last_col, min_row=top, max_row=top)
    chart.add_data(data, titles_from_data=True, from_rows=True)
    chart.set_categories(cats)
    for s_, color, dashed in zip(chart.series,
                                 [CHART_TEAL_LIGHT, CHART_TEAL, CHART_BLUE, CHART_ORANGE, CHART_RED],
                                 [True, False, False, False, True]):
        _style_line_series(s_, color, dashed=dashed)
    chart.height = 10
    chart.width = 24
    ws.add_chart(chart, f"A{notes_row + 6}")


# ---------------------------------------------------------------------------
# Summary sheet
# ---------------------------------------------------------------------------
def _write_summary_sheet(wb: Workbook, result: Optional[ProjectionResult], inputs: InputSet,
                          draft_notice: Optional[str] = None) -> None:
    ws = wb.create_sheet("Summary", 0)
    ws.sheet_view.showGridLines = False
    _autosize(ws, {"A": 42, "B": 20, "C": 60, "D": 3})

    title = ws.cell(row=1, column=1, value="Calora — heat-pump feasibility summary")
    title.font = Font(bold=True, size=14)

    row = 3
    if draft_notice:
        note_cell = ws.cell(row=2, column=1, value=draft_notice)
        note_cell.font = WARNING_FONT
        ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=3)
        row = 4

    if result is None or result.errors:
        ws.cell(row=row, column=1, value="Not computed — required inputs are still missing.").font = WARNING_FONT
        row += 1
        for err in (result.errors if result else []):
            ws.cell(row=row, column=1, value=f"  - {err}")
            row += 1
        row += 1
        missing = inputs.missing()
        ws.cell(row=row, column=1, value=f"{len(missing)} input(s) still TBD — see the Inputs sheet.").font = Font(bold=True)
        return

    def kv(label, value, fmt=None, note=None):
        nonlocal row
        ws.cell(row=row, column=1, value=label)
        c = ws.cell(row=row, column=2, value=value)
        if fmt and isinstance(value, (int, float)):
            c.number_format = fmt
        if note:
            ws.cell(row=row, column=3, value=note).font = NOTE_FONT
        row += 1

    ws.cell(row=row, column=1, value="Funding plan").font = Font(bold=True)
    row += 1
    kv("Funding requirement (DKK)", result.budget.total, "#,##0")
    kv("Equity (DKK)", result.funding.equity, "#,##0")
    kv("Grant receipt (DKK)", result.funding.grant_receipt, "#,##0",
       "Included only because grant_expected=1" if result.grant.grant_expected else None)
    kv("Debt drawdown (DKK)", result.funding.debt_drawdown, "#,##0")
    gap_note = "Positive = shortfall not covered by equity+grant+debt; negative = surplus"
    kv("Funding gap (DKK)", result.funding.funding_gap, "#,##0", gap_note)
    row += 1

    ws.cell(row=row, column=1, value="Project returns").font = Font(bold=True)
    row += 1
    kv("Project NPV, pre-grant (DKK)", result.project_npv_pre_grant, "#,##0")
    kv("Project NPV, post-grant (DKK)", result.project_npv_post_grant, "#,##0")
    kv("Project IRR, pre-grant", result.project_irr_pre_grant.value, "0.00%",
       result.project_irr_pre_grant.explanation)
    kv("Project IRR, post-grant", result.project_irr_post_grant.value, "0.00%",
       result.project_irr_post_grant.explanation)
    kv("Equity IRR", result.equity_irr.value, "0.00%", result.equity_irr.explanation)
    row += 1

    ws.cell(row=row, column=1, value="Basis").font = Font(bold=True)
    row += 1
    kv("All amounts are REAL (period-0 kroner); inflation", result.inflation_rate, "0.00%",
       "Nominal items (loan, tax depreciation, grant, funded working capital) are deflated by 1/(1+inflation)^n")
    kv("Discount rate used (real)", result.discount_rate_used, "0.00%",
       f"input basis: {result.discount_rate_basis}; Fisher: (1+nominal)/(1+inflation)-1")
    kv("Loan rate: nominal / real (Fisher)", result.loan_rate_real, "0.00%",
       f"nominal {result.loan_rate_nominal:.2%}" if result.loan_rate_nominal is not None else "")
    kv("Project IRR post-grant, nominal equivalent", result.project_irr_post_grant_nominal, "0.00%")
    kv("Grant tax treatment", result.grant_tax_treatment, "@")
    kv("Residual value at contract end (real DKK)", result.residual_value, "#,##0",
       f"Period {result.disposal_period}")
    row += 1

    ws.cell(row=row, column=1, value="Debt service and cash").font = Font(bold=True)
    row += 1
    kv("Whole-period DSCR (cash-weighted)", result.whole_period_dscr, "0.00",
       "sum(CFADS) / sum(total debt service) across periods with debt service -- one "
       "aggregate figure for the whole facility, not an average of yearly ratios")
    kv("Minimum DSCR (worst operating year, covenant test)", result.min_dscr, "0.00",
       f"Period {result.min_dscr_period}" if result.min_dscr_period is not None else result.dscr_explanation)
    kv("Minimum DSCR incl. commissioning year(s)", result.min_dscr_all, "0.00",
       f"Period {result.min_dscr_all_period}" if result.min_dscr_all_period is not None else "")
    kv("Average DSCR incl. commissioning (mean of yearly ratios)", result.avg_dscr, "0.00")
    kv("Average DSCR, operating years only", result.avg_dscr_operating, "0.00")
    kv("Minimum cash balance (DKK)", result.min_cash_balance, "#,##0",
       f"Period {result.min_cash_balance_period}")
    row += 1

    em = compute_emissions(inputs, result)
    if not em.errors:
        ws.cell(row=row, column=1, value="CO2 (see the Emissions (CO2) sheet)").font = Font(bold=True)
        row += 1
        kv("CO2 saved, first operating year (tCO2)", em.first_year_co2_saved_t, "#,##0")
        kv("CO2 saved, whole horizon (tCO2)", em.total_co2_saved_t, "#,##0",
           f"{em.reduction_vs_baseline:.0%} below the gas baseline -- grid factor: {em.grid_basis}")
        kv("Abatement cost, levelised (DKK/tCO2)", em.abatement_cost_dkk_per_t, "#,##0",
           "Negative = the heat pump cuts CO2 AND saves money over the horizon")
        row += 1

    if result.warnings:
        ws.cell(row=row, column=1, value="Warnings").font = Font(bold=True)
        row += 1
        for w in result.warnings:
            c = ws.cell(row=row, column=1, value=f"- {w}")
            c.font = WARNING_FONT
            ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=3)
            row += 1

    missing = inputs.missing()
    if missing:
        row += 1
        ws.cell(row=row, column=1, value=f"{len(missing)} input(s) still TBD (see Inputs sheet):").font = Font(bold=True)
        row += 1
        for i in missing[:15]:
            ws.cell(row=row, column=1, value=f"  - {i.id} ({i.label})")
            row += 1
        if len(missing) > 15:
            ws.cell(row=row, column=1, value=f"  ... and {len(missing) - 15} more")

    # ---- Charts (data lives in columns E:F, clear of the A:C content
    # above so neither gets in the other's way) --------------------------
    chart_col = 5  # E
    data_col_letter = get_column_letter(chart_col)
    val_col_letter = get_column_letter(chart_col + 1)

    ws.cell(row=2, column=chart_col, value="Chart data").font = NOTE_FONT

    funding_row0 = 3
    ws.cell(row=funding_row0 - 1, column=chart_col, value="Funding plan").font = Font(bold=True)
    funding_labels = ["Requirement", "Equity", "Grant", "Debt", "Funding gap"]
    funding_values = [result.budget.total, result.funding.equity, result.funding.grant_receipt,
                       result.funding.debt_drawdown, result.funding.funding_gap]
    for i, (lab, val) in enumerate(zip(funding_labels, funding_values)):
        ws.cell(row=funding_row0 + i, column=chart_col, value=lab)
        ws.cell(row=funding_row0 + i, column=chart_col + 1, value=val)

    npv_row0 = funding_row0 + len(funding_labels) + 2
    ws.cell(row=npv_row0 - 1, column=chart_col, value="Project NPV (DKK)").font = Font(bold=True)
    npv_labels = ["Pre-grant", "Post-grant"]
    npv_values = [result.project_npv_pre_grant, result.project_npv_post_grant]
    for i, (lab, val) in enumerate(zip(npv_labels, npv_values)):
        ws.cell(row=npv_row0 + i, column=chart_col, value=lab)
        ws.cell(row=npv_row0 + i, column=chart_col + 1, value=val)

    irr_row0 = npv_row0 + len(npv_labels) + 2
    ws.cell(row=irr_row0 - 1, column=chart_col, value="Project IRR").font = Font(bold=True)
    irr_labels = ["Pre-grant", "Post-grant"]
    irr_values = [result.project_irr_pre_grant.value, result.project_irr_post_grant.value]
    for i, (lab, val) in enumerate(zip(irr_labels, irr_values)):
        c = ws.cell(row=irr_row0 + i, column=chart_col, value=lab)
        vc = ws.cell(row=irr_row0 + i, column=chart_col + 1, value=val)
        if val is not None:
            vc.number_format = "0.00%"

    fund_chart = BarChart()
    fund_chart.type = "col"
    fund_chart.title = "Funding plan (DKK)"
    fund_chart.y_axis.title = "DKK"
    fund_chart.legend = None
    fdata = Reference(ws, min_col=chart_col + 1, min_row=funding_row0, max_row=funding_row0 + len(funding_labels) - 1)
    fcats = Reference(ws, min_col=chart_col, min_row=funding_row0, max_row=funding_row0 + len(funding_labels) - 1)
    fund_chart.add_data(fdata, titles_from_data=False)
    fund_chart.set_categories(fcats)
    fseries = fund_chart.series[0]
    fseries.graphicalProperties.solidFill = CHART_TEAL
    gap_color = CHART_RED if result.funding.funding_gap > 0 else CHART_GREEN
    _color_points(fseries, {1: CHART_BLUE, 2: CHART_GREEN, 3: CHART_ORANGE, 4: gap_color})
    fund_chart.height = 8
    fund_chart.width = 14
    ws.add_chart(fund_chart, f"{data_col_letter}20")

    npv_chart = BarChart()
    npv_chart.type = "col"
    npv_chart.title = "Project NPV (DKK)"
    npv_chart.legend = None
    ndata = Reference(ws, min_col=chart_col + 1, min_row=npv_row0, max_row=npv_row0 + len(npv_labels) - 1)
    ncats = Reference(ws, min_col=chart_col, min_row=npv_row0, max_row=npv_row0 + len(npv_labels) - 1)
    npv_chart.add_data(ndata, titles_from_data=False)
    npv_chart.set_categories(ncats)
    nseries = npv_chart.series[0]
    _color_points(nseries, {0: CHART_TEAL_LIGHT, 1: CHART_TEAL})
    npv_chart.height = 8
    npv_chart.width = 14
    ws.add_chart(npv_chart, f"{data_col_letter}38")

    if any(v is not None for v in irr_values):
        irr_chart = BarChart()
        irr_chart.type = "col"
        irr_chart.title = "Project IRR"
        irr_chart.legend = None
        irr_chart.y_axis.numFmt = "0%"
        idata = Reference(ws, min_col=chart_col + 1, min_row=irr_row0, max_row=irr_row0 + len(irr_labels) - 1)
        icats = Reference(ws, min_col=chart_col, min_row=irr_row0, max_row=irr_row0 + len(irr_labels) - 1)
        irr_chart.add_data(idata, titles_from_data=False)
        irr_chart.set_categories(icats)
        iseries = irr_chart.series[0]
        _color_points(iseries, {0: CHART_TEAL_LIGHT, 1: CHART_TEAL})
        irr_chart.height = 8
        irr_chart.width = 14
        ws.add_chart(irr_chart, f"{data_col_letter}56")


# ---------------------------------------------------------------------------
# Sensitivity sheet — computed snapshot
# ---------------------------------------------------------------------------
_SENSITIVITY_VARS = [
    "system_cop", "equivalent_full_load_hours", "electricity_price", "baseline_fuel_price",
    "capex_equipment", "provider_paid_maintenance_cost", "savings_share_tier1", "grant_rate",
    "grant_payment_delay_months", "loan_interest_rate", "loan_tenor_years", "commissioning_delay_months",
]


def _write_sensitivity_sheet(wb: Workbook, inputs: InputSet, base_result: Optional[ProjectionResult]) -> None:
    ws = wb.create_sheet("Sensitivity")
    ws.sheet_view.showGridLines = False
    header = ws.cell(
        row=1, column=1,
        value="Computed snapshot from sensitivity.py at export time — re-run the export to "
              "refresh. Ranges come only from each input's low/high values on the Inputs "
              "sheet; a variable with no range set is skipped rather than guessed.",
    )
    header.font = NOTE_FONT
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=8)

    if base_result is None or base_result.errors:
        ws.cell(row=3, column=1, value="Not computed — required inputs are still missing.").font = WARNING_FONT
        return

    row = 3
    headline_cols = ["customer_net_annual_savings", "provider_annual_revenue",
                      "project_npv", "min_dscr", "min_cash_balance", "funding_gap"]
    out_cols = ["value"] + headline_cols

    tornado_rows: List[Tuple[str, float, float]] = []

    for var_id in _SENSITIVITY_VARS:
        if var_id not in inputs:
            continue
        inp = inputs.get_input(var_id)
        if inp.low is None or inp.high is None:
            ws.cell(row=row, column=1, value=f"{var_id}: no low/high range set — skipped").font = NOTE_FONT
            row += 1
            continue

        ws.cell(row=row, column=1, value=f"One-variable sensitivity: {inp.label} ({var_id})").font = Font(bold=True)
        row += 1
        values = sens.default_range_from_input(inp, steps=5)
        df = sens.one_variable_sensitivity(inputs, var_id, values)
        _header_row(ws, row, out_cols, start_col=1)
        row += 1
        for _, r in df.iterrows():
            for j, col in enumerate(out_cols):
                ws.cell(row=row, column=1 + j, value=r[col])
            row += 1
        row += 1

        npv_series = df["project_npv"]
        if npv_series.notna().all() and len(npv_series) >= 2:
            tornado_rows.append((inp.label, float(npv_series.iloc[0]), float(npv_series.iloc[-1])))

    # ---- Tornado chart: which inputs move project NPV the most ----------
    if tornado_rows:
        tornado_rows.sort(key=lambda t: abs(t[2] - t[1]), reverse=True)
        tornado_rows = tornado_rows[:8]

        ws.cell(row=row, column=1, value="NPV sensitivity — tornado (top variables by impact)").font = Font(bold=True)
        row += 1
        t_data_row0 = row
        _header_row(ws, row, ["Variable", "NPV at low input", "NPV at high input",
                               "chart: base", "chart: range"], start_col=1)
        row += 1
        for label, npv_lo, npv_hi in tornado_rows:
            npv_min, npv_max = min(npv_lo, npv_hi), max(npv_lo, npv_hi)
            ws.cell(row=row, column=1, value=label)
            ws.cell(row=row, column=2, value=npv_lo)
            ws.cell(row=row, column=3, value=npv_hi)
            ws.cell(row=row, column=4, value=npv_min)
            ws.cell(row=row, column=5, value=npv_max - npv_min)
            row += 1
        t_data_row1 = row - 1

        tornado_chart = BarChart()
        tornado_chart.type = "bar"
        tornado_chart.grouping = "stacked"
        tornado_chart.overlap = 100
        tornado_chart.title = "Project NPV sensitivity by variable (post-grant, DKK)"
        tornado_chart.legend = None
        tdata = Reference(ws, min_col=4, max_col=5, min_row=t_data_row0, max_row=t_data_row1)
        tcats = Reference(ws, min_col=1, min_row=t_data_row0, max_row=t_data_row1)
        tornado_chart.add_data(tdata, titles_from_data=True)
        tornado_chart.set_categories(tcats)
        base_s = tornado_chart.series[0]
        base_s.graphicalProperties.noFill = True
        base_s.graphicalProperties.line.noFill = True
        delta_s = tornado_chart.series[1]
        delta_s.graphicalProperties.solidFill = CHART_TEAL
        tornado_chart.height = 10
        tornado_chart.width = 20
        ws.add_chart(tornado_chart, f"A{row + 1}")
        row += 22

    ws.cell(row=row, column=1, value="Grant vs no-grant").font = Font(bold=True)
    row += 1
    gv_df = sens.grant_vs_no_grant(inputs)
    gv_header_row = row
    _header_row(ws, row, ["scenario"] + headline_cols, start_col=1)
    row += 1
    gv_data_row0 = row
    for _, r in gv_df.iterrows():
        ws.cell(row=row, column=1, value=r["scenario"])
        for j, col in enumerate(headline_cols):
            ws.cell(row=row, column=2 + j, value=r[col])
        row += 1
    gv_data_row1 = row - 1
    row += 1

    if gv_df["project_npv"].notna().all():
        npv_col = 1 + headline_cols.index("project_npv") + 1  # +1 for the scenario column, +1 to 1-index
        gv_chart = BarChart()
        gv_chart.type = "col"
        gv_chart.title = "Project NPV: grant vs. no grant (DKK)"
        gv_chart.legend = None
        gdata = Reference(ws, min_col=npv_col, min_row=gv_data_row0, max_row=gv_data_row1)
        gcats = Reference(ws, min_col=1, min_row=gv_data_row0, max_row=gv_data_row1)
        gv_chart.add_data(gdata, titles_from_data=False)
        gv_chart.set_categories(gcats)
        gseries = gv_chart.series[0]
        _color_points(gseries, {0: CHART_TEAL_LIGHT, 1: CHART_TEAL})
        gv_chart.height = 8
        gv_chart.width = 14
        ws.add_chart(gv_chart, f"A{row}")
        row += 18

    elec = inputs.get_input("electricity_price")
    fuel = inputs.get_input("baseline_fuel_price")
    if elec.low is not None and elec.high is not None and fuel.low is not None and fuel.high is not None:
        ws.cell(row=row, column=1, value="Electricity price vs fuel price").font = Font(bold=True)
        row += 1
        df = sens.two_variable_sensitivity(
            inputs, "electricity_price", sens.default_range_from_input(elec, steps=3),
            "baseline_fuel_price", sens.default_range_from_input(fuel, steps=3),
        )
        cols2 = ["electricity_price", "baseline_fuel_price"] + headline_cols
        _header_row(ws, row, cols2, start_col=1)
        row += 1
        for _, r in df.iterrows():
            for j, col in enumerate(cols2):
                ws.cell(row=row, column=1 + j, value=r[col])
            row += 1

    _autosize(ws, {"A": 40, "B": 18, "C": 20, "D": 20, "E": 16, "F": 16, "G": 16, "H": 16})


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Funding Gap sheet -- always a computed snapshot (reruns the engine via
# funding_gap.py, same non-mutating with_overrides()/run_projection()
# pattern as the Sensitivity sheet, no new formulas of its own).
# ---------------------------------------------------------------------------
def _write_funding_gap_sheet(wb: Workbook, inputs: InputSet, result: Optional[ProjectionResult]) -> None:
    ws = wb.create_sheet("Funding Gap")
    ws.sheet_view.showGridLines = False
    _autosize(ws, {"A": 42, "B": 20, "C": 66, "D": 3})

    title = ws.cell(row=1, column=1, value="Funding gap — how could it be closed?")
    title.font = Font(bold=True, size=14)
    ws.cell(row=2, column=1,
            value="A computed snapshot (not a live formula sheet) — re-run the export after changing Inputs.").font = NOTE_FONT

    row = 4

    def kv(label, value, fmt=None, note=None):
        nonlocal row
        ws.cell(row=row, column=1, value=label)
        c = ws.cell(row=row, column=2, value=value)
        if fmt and isinstance(value, (int, float)):
            c.number_format = fmt
        if note:
            ws.cell(row=row, column=3, value=note).font = NOTE_FONT
        row += 1

    if result is None or result.errors or result.funding is None:
        ws.cell(row=row, column=1, value="Not computed — required inputs are still missing.").font = WARNING_FONT
        return

    gap = result.funding.funding_gap
    kv("Current funding gap (DKK)", gap, "#,##0",
       "Positive = shortfall not covered by equity+grant+debt; negative = surplus")
    row += 1

    if gap <= 0:
        ws.cell(row=row, column=1,
                value="No gap to close — the current plan already fully funds the project.").font = Font(bold=True)
        return

    loan_opt = close_gap_with_loan(inputs)
    grant_opt = close_gap_with_grant(inputs)

    ws.cell(row=row, column=1, value="Option 1 — close it with a bigger loan (grant & equity unchanged)").font = Font(bold=True)
    row += 1
    kv("Current loan (DKK)", loan_opt.current_loan_amount, "#,##0")
    kv("Needed loan (DKK)", loan_opt.needed_loan_amount, "#,##0",
       f"+{loan_opt.additional_loan_needed:,.0f} DKK vs. today's proposed loan")
    kv("Resulting minimum DSCR", loan_opt.resulting_min_dscr, "0.00",
       f"Period {loan_opt.resulting_min_dscr_period}" if loan_opt.resulting_min_dscr_period is not None else None)
    kv("Resulting whole-period DSCR", loan_opt.resulting_whole_period_dscr, "0.00")
    row += 1

    ws.cell(row=row, column=1, value="Option 2 — close it with a bigger grant (loan & equity unchanged)").font = Font(bold=True)
    row += 1
    kv("Current grant cash (DKK)", grant_opt.current_grant_cash, "#,##0")
    kv("Needed grant cash (DKK)", grant_opt.needed_grant_cash, "#,##0")
    kv("Implied grant-eligible cost base (DKK)", grant_opt.needed_grant_eligible_cost, "#,##0",
       f"At today's grant rate ({grant_opt.grant_rate_used:.0%})")
    if grant_opt.grant_cap_would_block:
        c = kv_cell = ws.cell(row=row, column=1,
                               value=f"WARNING: a grant_cap of {grant_opt.grant_cap_value:,.0f} DKK would block this — the cap would need to be raised too.")
        c.font = WARNING_FONT
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=3)
        row += 1
    kv("Resulting minimum DSCR", grant_opt.resulting_min_dscr, "0.00",
       "Unchanged from today — the loan itself is not touched by this option")
    row += 1

    ws.cell(row=row, column=1,
            value="Equity is held fixed throughout; the loan interest rate is not offered as a lever here "
                  "— it does not affect the funding gap, only the affordability (DSCR) of whichever loan "
                  "size is chosen.").font = NOTE_FONT
    row += 2

    # ---- Chart: additional financing needed, loan-only vs grant-only ----
    chart_col = 5  # E
    data_col_letter = get_column_letter(chart_col)
    ws.cell(row=3, column=chart_col, value="Chart data").font = NOTE_FONT

    need_row0 = 4
    ws.cell(row=need_row0 - 1, column=chart_col, value="Additional financing needed (DKK)").font = Font(bold=True)
    need_labels = ["Loan-only option", "Grant-only option"]
    need_values = [loan_opt.additional_loan_needed, grant_opt.needed_grant_cash - grant_opt.current_grant_cash]
    for i, (lab, val) in enumerate(zip(need_labels, need_values)):
        ws.cell(row=need_row0 + i, column=chart_col, value=lab)
        ws.cell(row=need_row0 + i, column=chart_col + 1, value=val)

    need_chart = BarChart()
    need_chart.type = "col"
    need_chart.title = "Additional financing needed to close the gap"
    need_chart.y_axis.title = "DKK"
    need_chart.legend = None
    ndata = Reference(ws, min_col=chart_col + 1, min_row=need_row0, max_row=need_row0 + len(need_labels) - 1)
    ncats = Reference(ws, min_col=chart_col, min_row=need_row0, max_row=need_row0 + len(need_labels) - 1)
    need_chart.add_data(ndata, titles_from_data=False)
    need_chart.set_categories(ncats)
    _color_points(need_chart.series[0], {0: CHART_TEAL, 1: CHART_BLUE})
    need_chart.height = 8
    need_chart.width = 14
    ws.add_chart(need_chart, f"{data_col_letter}16")

    dscr_row0 = need_row0 + len(need_labels) + 2
    ws.cell(row=dscr_row0 - 1, column=chart_col, value="Resulting minimum DSCR (x)").font = Font(bold=True)
    dscr_labels = ["Today", "Loan-only option", "Grant-only option"]
    dscr_values = [result.min_dscr, loan_opt.resulting_min_dscr, grant_opt.resulting_min_dscr]
    for i, (lab, val) in enumerate(zip(dscr_labels, dscr_values)):
        ws.cell(row=dscr_row0 + i, column=chart_col, value=lab)
        ws.cell(row=dscr_row0 + i, column=chart_col + 1, value=val)

    dscr_chart = BarChart()
    dscr_chart.type = "col"
    dscr_chart.title = "Resulting minimum DSCR by option"
    dscr_chart.y_axis.title = "DSCR (x)"
    dscr_chart.legend = None
    ddata = Reference(ws, min_col=chart_col + 1, min_row=dscr_row0, max_row=dscr_row0 + len(dscr_labels) - 1)
    dcats = Reference(ws, min_col=chart_col, min_row=dscr_row0, max_row=dscr_row0 + len(dscr_labels) - 1)
    dscr_chart.add_data(ddata, titles_from_data=False)
    dscr_chart.set_categories(dcats)
    _color_points(dscr_chart.series[0], {0: CHART_TEAL_LIGHT, 1: CHART_ORANGE, 2: CHART_GREEN})
    dscr_chart.height = 8
    dscr_chart.width = 14
    ws.add_chart(dscr_chart, f"{data_col_letter}34")


# ---------------------------------------------------------------------------
# Grant scenarios sheet (added 2026-09-28)
# ---------------------------------------------------------------------------
GRANT_SCENARIO_RATES = (0.40, 0.45, 0.50, 0.55, 0.60)
SCENARIO_COLORS = ["B00020", "E65100", "1F4E5F", "1565C0", "2E7D32"]
METHOD_LABELS = {"equal_principal": "Equal principal", "sculpted": "Sculpted"}


def run_grant_scenarios(inputs: InputSet, rates=GRANT_SCENARIO_RATES,
                        methods=("equal_principal", "sculpted")) -> List[dict]:
    """Grant-rate x repayment-method grid. For each combination the grant is
    switched on (grant_expected=1) and the loan is re-sized with
    close_gap_with_loan so the funding gap closes; everything else is taken
    from `inputs` unchanged. Pure re-runs of the engine -- no new formulas."""
    out = []
    for method in methods:
        for rate in rates:
            i = inputs.with_overrides({"grant_rate": rate, "grant_expected": 1,
                                       "loan_repayment_method": method})
            loan = round(close_gap_with_loan(i).needed_loan_amount, -3) + 1000.0
            r = run_projection(i.with_overrides({"loan_amount": loan}))
            out.append(dict(method=method, rate=rate, loan=loan, result=r))
    return out


def _write_grant_scenarios_sheet(wb: Workbook, inputs: InputSet) -> None:
    ws = wb.create_sheet("Grant Scenarios")
    ws.sheet_view.showGridLines = False
    base = run_projection(inputs.with_overrides({"grant_expected": 1}))
    if base.errors:
        ws.cell(row=1, column=1, value="Not computed — required inputs are still missing.").font = WARNING_FONT
        return
    scen = run_grant_scenarios(inputs)
    covenant = inputs.value("dscr_covenant") or DSCR_COVENANT_REFERENCE
    target = inputs.value("sculpting_target_dscr")

    ws.cell(row=1, column=1, value="Grant scenarios — 40% to 60% grant, equal-principal vs. sculpted loan").font = Font(bold=True, size=14)
    ws.cell(row=2, column=1, value=(
        f"Computed snapshot. For every scenario the grant is switched ON and the loan is re-sized to close "
        f"the funding gap (contingency funded as per grant_covers_contingency). Covenant {covenant:.2f}x; "
        f"sculpting target {target:.2f}x. Re-run the export after changing Inputs.")).font = NOTE_FONT

    # ---- Summary table ----
    hdr = ["Method", "Grant rate", "Grant (DKK)", "Loan (DKK)", "Min DSCR", "Min DSCR period",
           "Whole-period DSCR", "Periods below covenant", "Min cash (DKK)", "NPV post-grant (DKK)", "IRR post-grant"]
    _header_row(ws, 4, hdr)
    row = 5
    for sc in scen:
        r = sc["result"]
        vals = [METHOD_LABELS[sc["method"]], sc["rate"], r.funding.grant_receipt, sc["loan"], r.min_dscr,
                r.min_dscr_period, r.whole_period_dscr,
                ", ".join(str(x) for x in r.covenant_breach_periods) or "none",
                r.min_cash_balance, r.project_npv_post_grant, r.project_irr_post_grant.value]
        fmts = [None, "0%", "#,##0", "#,##0", "0.00", None, "0.00", None, "#,##0", "#,##0", "0.0%"]
        for j, (v, f) in enumerate(zip(vals, fmts)):
            c = ws.cell(row=row, column=1 + j, value=v)
            c.border = BOX
            if f:
                c.number_format = f
        if r.covenant_breach_periods:
            ws.cell(row=row, column=5).font = WARNING_FONT
            ws.cell(row=row, column=8).font = WARNING_FONT
        row += 1
    _autosize(ws, {"A": 18, "B": 11, "C": 14, "D": 14, "E": 10, "F": 10, "G": 12, "H": 16, "I": 14, "J": 16, "K": 12})

    # ---- Per-period tables (chart data) ----
    n_periods = len(base.periods)
    labels = [f"P{p.period}" + (" (commissioning)" if (p.period > 0 and not p.is_operating) else
                                 f" / yr {sum(1 for q in base.periods[:p.period + 1] if q.is_operating)}" if p.is_operating else "")
              for p in base.periods]

    def block(title, key, method, start_row, fmt):
        ws.cell(row=start_row, column=1, value=title).font = Font(bold=True)
        _header_row(ws, start_row + 1, ["Scenario"] + labels)
        rr = start_row + 2
        for sc in [s for s in scen if s["method"] == method]:
            ws.cell(row=rr, column=1, value=f"Grant {sc['rate']:.0%}")
            for j, p in enumerate(sc["result"].periods):
                v = getattr(p, key)
                if key != "dscr" and v is not None:
                    v = v / 1e6
                c = ws.cell(row=rr, column=2 + j, value=v)
                c.number_format = fmt
            rr += 1
        if key == "dscr":
            ws.cell(row=rr, column=1, value=f"Covenant {covenant:.2f}x")
            for j in range(n_periods):
                ws.cell(row=rr, column=2 + j, value=covenant).number_format = fmt
            rr += 1
        return start_row + 2, rr - 1

    r0 = row + 2
    blocks = {}
    for method in ("equal_principal", "sculpted"):
        a, b = block(f"DSCR by period — {METHOD_LABELS[method]}", "dscr", method, r0, "0.00")
        blocks[("dscr", method)] = (a, b); r0 = b + 3
    for method in ("equal_principal", "sculpted"):
        a, b = block(f"Debt balance at period end (mDKK) — {METHOD_LABELS[method]}", "debt_closing", method, r0, "0.00")
        blocks[("debt", method)] = (a, b); r0 = b + 3
    for method in ("equal_principal", "sculpted"):
        a, b = block(f"Closing cash (mDKK) — {METHOD_LABELS[method]}", "closing_cash", method, r0, "0.00")
        blocks[("cash", method)] = (a, b); r0 = b + 3
    last_col = 1 + n_periods

    # ---- Charts ----
    chart_col_letter = get_column_letter(last_col + 2)
    anchor = 4

    # 1. Funding mix (equal-principal rows: loan sizing is identical for both methods)
    fm = BarChart(); fm.type = "col"; fm.grouping = "stacked"; fm.overlap = 100
    fm.title = "Funding mix by grant rate (DKK)"
    data = Reference(ws, min_col=3, max_col=4, min_row=4, max_row=4 + len(GRANT_SCENARIO_RATES))
    fm.add_data(data, titles_from_data=True)
    fm.set_categories(Reference(ws, min_col=2, min_row=5, max_row=4 + len(GRANT_SCENARIO_RATES)))
    fm.series[0].graphicalProperties.solidFill = CHART_GREEN
    fm.series[1].graphicalProperties.solidFill = CHART_TEAL
    fm.height, fm.width = 8, 16
    ws.add_chart(fm, f"{chart_col_letter}{anchor}")

    # 2. Min DSCR by grant rate, both methods, + covenant line
    md_row = r0
    ws.cell(row=md_row, column=1, value="Minimum DSCR by grant rate").font = Font(bold=True)
    _header_row(ws, md_row + 1, ["Grant rate", "Equal principal", "Sculpted", "Covenant"])
    for k, rate in enumerate(GRANT_SCENARIO_RATES):
        eq = next(s for s in scen if s["method"] == "equal_principal" and s["rate"] == rate)["result"].min_dscr
        sc_ = next(s for s in scen if s["method"] == "sculpted" and s["rate"] == rate)["result"].min_dscr
        for j, v in enumerate([rate, eq, sc_, covenant]):
            c = ws.cell(row=md_row + 2 + k, column=1 + j, value=v)
            c.number_format = "0%" if j == 0 else "0.00"
    mb = LineChart(); mb.title = "Minimum DSCR — equal principal vs. sculpted (dashed = covenant)"
    mb.y_axis.title = "DSCR (x)"
    mb.add_data(Reference(ws, min_col=2, max_col=4, min_row=md_row + 1, max_row=md_row + 1 + len(GRANT_SCENARIO_RATES)), titles_from_data=True)
    cats = Reference(ws, min_col=1, min_row=md_row + 2, max_row=md_row + 1 + len(GRANT_SCENARIO_RATES))
    mb.set_categories(cats)
    _style_line_series(mb.series[0], CHART_TEAL_LIGHT)
    _style_line_series(mb.series[1], CHART_TEAL)
    _style_line_series(mb.series[2], CHART_ORANGE, dashed=True, with_marker=False)
    mb.y_axis.scaling.min = 0
    mb.height, mb.width = 8, 16
    ws.add_chart(mb, f"{chart_col_letter}{anchor + 17}")

    # 3/4. DSCR by period line charts
    cats_p = Reference(ws, min_col=2, max_col=last_col, min_row=blocks[("dscr", "equal_principal")][0] - 1)
    pos = anchor + 34
    for method in ("equal_principal", "sculpted"):
        a, b = blocks[("dscr", method)]
        lc = LineChart(); lc.title = f"DSCR by period — {METHOD_LABELS[method]} (dashed = covenant)"
        lc.y_axis.title = "DSCR (x)"
        # cap the axis: a sculpted loan's final, part-repaid year can show a
        # very high one-off DSCR that would flatten every other point
        lc.y_axis.scaling.min = 0.5
        lc.y_axis.scaling.max = 3.0
        lc.add_data(Reference(ws, min_col=1, max_col=last_col, min_row=a, max_row=b), titles_from_data=True, from_rows=True)
        lc.set_categories(cats_p)
        for k, srs in enumerate(lc.series):
            if k < len(SCENARIO_COLORS):
                _style_line_series(srs, SCENARIO_COLORS[k])
            else:
                _style_line_series(srs, "666666", dashed=True, with_marker=False)
        lc.height, lc.width = 9, 22
        ws.add_chart(lc, f"{chart_col_letter}{pos}")
        pos += 19

    # 5. Debt balance, 50% grant, both methods
    bal_row = md_row + 3 + len(GRANT_SCENARIO_RATES)
    ws.cell(row=bal_row, column=1, value="Debt balance at period end, 50% grant (mDKK)").font = Font(bold=True)
    _header_row(ws, bal_row + 1, ["Method"] + labels)
    for k, method in enumerate(("equal_principal", "sculpted")):
        sc_ = next(s for s in scen if s["method"] == method and s["rate"] == 0.50)["result"]
        ws.cell(row=bal_row + 2 + k, column=1, value=METHOD_LABELS[method])
        for j, p in enumerate(sc_.periods):
            ws.cell(row=bal_row + 2 + k, column=2 + j, value=p.debt_closing / 1e6).number_format = "0.00"
    bl = LineChart(); bl.title = "Debt balance — 50% grant: equal principal vs. sculpted"
    bl.y_axis.title = "mDKK"
    bl.add_data(Reference(ws, min_col=1, max_col=last_col, min_row=bal_row + 2, max_row=bal_row + 3), titles_from_data=True, from_rows=True)
    bl.set_categories(Reference(ws, min_col=2, max_col=last_col, min_row=bal_row + 1))
    _style_line_series(bl.series[0], CHART_TEAL_LIGHT)
    _style_line_series(bl.series[1], CHART_TEAL)
    bl.height, bl.width = 9, 22
    ws.add_chart(bl, f"{chart_col_letter}{pos}")
    pos += 19

    # 6. NPV and IRR by grant rate
    nb = BarChart(); nb.type = "col"; nb.title = "Project NPV post-grant by grant rate (DKK)"; nb.legend = None
    nb.add_data(Reference(ws, min_col=10, min_row=5, max_row=4 + len(GRANT_SCENARIO_RATES)), titles_from_data=False)
    nb.set_categories(Reference(ws, min_col=2, min_row=5, max_row=4 + len(GRANT_SCENARIO_RATES)))
    nb.series[0].graphicalProperties.solidFill = CHART_GREEN
    nb.height, nb.width = 8, 16
    ws.add_chart(nb, f"{chart_col_letter}{pos}")
    ib = BarChart(); ib.type = "col"; ib.title = "Project IRR post-grant by grant rate"; ib.legend = None
    ib.add_data(Reference(ws, min_col=11, min_row=5, max_row=4 + len(GRANT_SCENARIO_RATES)), titles_from_data=False)
    ib.set_categories(Reference(ws, min_col=2, min_row=5, max_row=4 + len(GRANT_SCENARIO_RATES)))
    ib.series[0].graphicalProperties.solidFill = CHART_BLUE
    ib.y_axis.number_format = "0%"
    ib.height, ib.width = 8, 16
    ws.add_chart(ib, f"{chart_col_letter}{pos + 17}")


# ---------------------------------------------------------------------------
# Viability sheet (added 2026-09-28): is the project viable at 0/40..60% grant?
# ---------------------------------------------------------------------------
VIABILITY_RATES = (0.0, 0.40, 0.45, 0.50, 0.55, 0.60)
PASS_FILL = PatternFill("solid", fgColor="E6F2E7")
FAIL_FILL = PatternFill("solid", fgColor="FBE6E3")


def _sculpted_best(inputs: InputSet, rate: float):
    """Sculpted run at the configured target; if that leaves a covenant breach,
    retry at lower targets (down to the 1.30x benchmark) and report the first
    that clears. Returns (result, target_used)."""
    base_target = float(inputs.value("sculpting_target_dscr") or 1.40)
    tried = [base_target] + [t for t in (1.35, 1.30) if t < base_target]
    last = None
    for t in tried:
        i = inputs.with_overrides({"grant_rate": rate, "grant_expected": 1,
                                   "loan_repayment_method": "sculpted", "sculpting_target_dscr": t})
        loan = round(close_gap_with_loan(i).needed_loan_amount, -3) + 1000.0
        r = run_projection(i.with_overrides({"loan_amount": loan}))
        last = (r, t)
        if not r.covenant_breach_periods:
            return last
    return last


def _write_viability_sheet(wb: Workbook, inputs: InputSet) -> None:
    ws = wb.create_sheet("Viability", 1)  # right after Summary
    ws.sheet_view.showGridLines = False
    probe = run_projection(inputs.with_overrides({"grant_expected": 1}))
    if probe.errors:
        ws.cell(row=1, column=1, value="Not computed — required inputs are still missing.").font = WARNING_FONT
        return
    hurdle = real_discount_rate(inputs)
    covenant = inputs.value("dscr_covenant") or DSCR_COVENANT_REFERENCE

    ws.cell(row=1, column=1, value="Is the project viable? — by grant rate").font = Font(bold=True, size=14)
    ws.cell(row=2, column=1, value=(
        f"Two tests, both must pass. Investor test: project IRR post-grant (real) >= hurdle ({hurdle:.1%} real, = discount "
        f"rate, i.e. NPV > 0). Bank test: every operating year's DSCR >= covenant ({covenant:.2f}x). Loan re-sized "
        f"per scenario to close the funding gap. Sculpted: configured target, lowered to 1.35x/1.30x only if needed."
    )).font = NOTE_FONT
    ws.cell(row=3, column=1, value=(
        "Revenue rests on generic assumptions (no customer data yet); O&M 5% of CAPEX; corporate overhead is a "
        "placeholder; all values are illustrative demonstration values.")).font = NOTE_FONT

    hdr = ["Grant rate", "Grant (DKK)", "Loan (DKK)", "Project IRR", "NPV (DKK)", "Investor test",
           "Min DSCR equal principal", "Bank test (equal principal)", "Min DSCR sculpted", "Sculpted target used",
           "Bank test (sculpted)", "Verdict"]
    _header_row(ws, 5, hdr)
    row = 6
    for rate in VIABILITY_RATES:
        i = inputs.with_overrides({"grant_rate": rate, "grant_expected": 1, "loan_repayment_method": "equal_principal"})
        loan = round(close_gap_with_loan(i).needed_loan_amount, -3) + 1000.0
        eq = run_projection(i.with_overrides({"loan_amount": loan}))
        sc, t_used = _sculpted_best(inputs, rate)
        irr = eq.project_irr_post_grant.value
        inv_ok = irr is not None and irr >= hurdle and eq.project_npv_post_grant > 0
        eq_ok = not eq.covenant_breach_periods
        sc_ok = not sc.covenant_breach_periods
        if inv_ok and eq_ok:
            verdict = "Viable"
        elif inv_ok and sc_ok:
            verdict = "Viable with sculpted loan" + (f" ({t_used:.2f}x target)" if t_used < float(inputs.value("sculpting_target_dscr") or 1.40) else "")
        else:
            verdict = "Not viable"
        vals = [rate, eq.funding.grant_receipt, loan, irr, eq.project_npv_post_grant,
                "PASS" if inv_ok else "FAIL", eq.min_dscr, "PASS" if eq_ok else "FAIL",
                sc.min_dscr, t_used, "PASS" if sc_ok else "FAIL", verdict]
        fmts = ["0%", "#,##0", "#,##0", "0.0%", "#,##0", None, "0.00", None, "0.00", "0.00", None, None]
        for j, (v, f) in enumerate(zip(vals, fmts)):
            c = ws.cell(row=row, column=1 + j, value=v)
            c.border = BOX
            if f:
                c.number_format = f
            if v in ("PASS", "FAIL"):
                c.fill = PASS_FILL if v == "PASS" else FAIL_FILL
                c.alignment = Alignment(horizontal="center")
        vc = ws.cell(row=row, column=12)
        vc.font = Font(bold=True, color=(CHART_RED if verdict == "Not viable" else CHART_GREEN))
        vc.fill = FAIL_FILL if verdict == "Not viable" else PASS_FILL
        # chart helper columns: hurdle, covenant
        ws.cell(row=row, column=14, value=hurdle).number_format = "0.0%"
        ws.cell(row=row, column=15, value=covenant).number_format = "0.00"
        row += 1
    last = row - 1
    ws.cell(row=5, column=14, value="Hurdle").font = NOTE_FONT
    ws.cell(row=5, column=15, value="Covenant").font = NOTE_FONT
    _autosize(ws, {"A": 10, "B": 13, "C": 13, "D": 11, "E": 13, "F": 12, "G": 13, "H": 15, "I": 12,
                   "J": 12, "K": 13, "L": 34, "N": 9, "O": 9})
    for c in range(1, 13):
        ws.cell(row=5, column=c).alignment = Alignment(wrap_text=True, horizontal="center", vertical="center")
    ws.row_dimensions[5].height = 45

    cats = Reference(ws, min_col=1, min_row=6, max_row=last)

    # Charts are plain single-type line charts (no bar+line combos, no
    # per-point colours) so they render in every spreadsheet app -- combo
    # charts are dropped by some viewers (e.g. Apple Numbers / Quick Look).
    # Chart 1: investor test -- IRR vs hurdle
    ic = LineChart()
    ic.title = f"Investor test: IRR vs. {hurdle:.0%} hurdle"
    ic.y_axis.title = "IRR"; ic.y_axis.number_format = "0%"; ic.x_axis.title = "Grant rate"
    ic.add_data(Reference(ws, min_col=4, min_row=5, max_row=last), titles_from_data=True)
    ic.add_data(Reference(ws, min_col=14, min_row=5, max_row=last), titles_from_data=True)
    ic.set_categories(cats)
    _style_line_series(ic.series[0], CHART_GREEN)
    _style_line_series(ic.series[1], CHART_ORANGE, dashed=True, with_marker=False)
    ic.y_axis.scaling.min = 0
    ic.height, ic.width = 9, 16
    ws.add_chart(ic, f"A{last + 3}")

    # Chart 2: bank test -- min DSCR equal vs sculpted vs covenant
    bc = LineChart()
    bc.title = f"Bank test: min DSCR vs. {covenant:.2f}x covenant"
    bc.y_axis.title = "Min DSCR (x)"; bc.x_axis.title = "Grant rate"
    bc.add_data(Reference(ws, min_col=7, min_row=5, max_row=last), titles_from_data=True)
    bc.add_data(Reference(ws, min_col=9, min_row=5, max_row=last), titles_from_data=True)
    bc.add_data(Reference(ws, min_col=15, min_row=5, max_row=last), titles_from_data=True)
    bc.set_categories(cats)
    _style_line_series(bc.series[0], CHART_TEAL_LIGHT)
    _style_line_series(bc.series[1], CHART_TEAL)
    _style_line_series(bc.series[2], CHART_ORANGE, dashed=True, with_marker=False)
    bc.y_axis.scaling.min = 0
    bc.height, bc.width = 9, 18
    ws.add_chart(bc, f"H{last + 3}")


def export_workbook(inputs: InputSet, path: str, draft_notice: Optional[str] = None) -> ProjectionResult:
    """Build the full workbook and save it to `path`. Returns the
    ProjectionResult so the caller can inspect/log it too.

    `draft_notice`, when given, is written as a highlighted banner at the
    top of the Summary sheet (e.g. to flag that some inputs are placeholder
    values pending confirmation) — it changes nothing about the numbers
    themselves, only how visibly the workbook says "this is a draft."
    """
    result = run_projection(inputs)

    wb = Workbook()
    wb.remove(wb.active)  # drop the default empty sheet

    _write_summary_sheet(wb, result, inputs, draft_notice=draft_notice)
    refs = _write_inputs_sheet(wb, inputs)

    if not result.errors:
        horizon = int(round(inputs.require("analysis_horizon_years")))
        _write_energy_savings_sheet(wb, horizon)
    else:
        # Still give the modeller an Energy and Savings sheet to look at once
        # enough inputs exist; with a fully-TBD input set we don't know the
        # horizon yet, so skip it rather than guess one.
        pass

    _write_cashflow_sheet(wb, result)
    _write_emissions_sheet(wb, inputs, result)
    _write_gas_scenarios_sheet(wb, inputs)
    _write_sensitivity_sheet(wb, inputs, result)
    _write_funding_gap_sheet(wb, inputs, result)
    _write_grant_scenarios_sheet(wb, inputs)
    _write_viability_sheet(wb, inputs)

    wb.save(path)
    return result
