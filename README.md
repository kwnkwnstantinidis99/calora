<p align="center">
  <img src="webapp/static/brand/calora-mark.svg" width="96" alt="Calora logo">
</p>

<h1 align="center">Calora</h1>

<p align="center"><b>Is this heat pump worth building?</b><br>Investment studio for replacing industrial gas boilers with heat pumps.</p>

![Calora overview](docs/overview-light.png)

A financial feasibility model for replacing an industrial gas boiler with a heat pump, with a signed-in web app on top.

It compares the gas boiler with a heat pump year by year, finances the investment with grants, debt and equity, and tests whether the project is viable for both an investor (IRR above the hurdle rate, positive NPV) and a lender (DSCR above the covenant in every year). Third-party financing with a savings split between investor and site owner is one of the commercial structures it can model.

All input values are illustrative demonstration values (a 1.5 MW small case and a 4 MW large case), not data from any real project.

## Screenshots

| | |
|---|---|
| ![Sign-in](docs/login.png) | ![Overview, dark mode](docs/overview-dark.png) |
| ![All assumptions drawer](docs/assumptions.png) | ![Break-even analysis](docs/break-even.png) |

![Subsidy matrix: grant rate × heat-pump size](docs/subsidy-matrix.png)

## Features

- Year-by-year cash flow: energy, savings, depreciation, tax, debt service, cash balance
- Equal-principal or sculpted loan repayment, loan sized to the funding gap
- NPV, IRR, DSCR, payback, levelized cost of heat (LCOH), debt capacity
- Break-even analysis and tornado charts
- Customer-savings view and a customer proposal PDF
- Danish market prices (Energinet Energi Data Service), customer bill build-up and flexibility value
- One-variable, grant-rate and no-grant sensitivity grids, grant rate × heat-pump size matrix
- Monte Carlo simulation of price, CAPEX, COP, hours and grant uncertainty
- Saved and compared scenarios, PDF report export, CO2 savings
- User accounts with viewer / analyst / admin roles

## Structure

- `heatpump_model/` – the calculation engine (pure Python, no web code)
- `webapp/` – FastAPI back end and the browser front end (`webapp/static/`)
- `tests/`, `webapp/tests/` – pytest suites

## Run locally

Requires Python 3.10+. Clone the repo, then:

```
./start.sh
```

The first start installs the dependencies (1-2 minutes). Open http://127.0.0.1:8001 and sign in with the demo account:

| E-mail | Password | Role |
|---|---|---|
| dummyacc@heatpump.com | Examplepassword | viewer (runs the model, cannot save) |

The app listens on your own computer only. For full access (saving scenarios, preset library, user management), create an admin account in a second terminal and restart `./start.sh`:

```
source .venv/bin/activate
python -m webapp.cli create-user --email you@example.com --name "Your Name" --role admin
```

Run the tests with `python -m pytest tests webapp/tests -q`.

## Model basis and conventions

- **Real terms.** Every amount is in real period-0 kroner. Prices, costs and escalations are entered in real terms. The loan, tax depreciation, loss carry-forwards, the grant and the funded working capital are fixed in kroner, so the engine deflates them by `1/(1+inflation_rate)^n` (default inflation 2%, the Nationalbank/ECB target). The loan is quoted at its nominal rate. Its deflated payments cost exactly the Fisher real rate `(1+i)/(1+inflation)-1`. The discount rate is entered nominal by default (`discount_rate_basis`) and converted with Fisher. IRRs are real, and the result also gives the nominal equivalent. Setting `inflation_rate = 0` reproduces the old numbers.
- **Grant tax** (`grant_tax_treatment`). By default (`reduce_base`) the grant reduces the tax depreciation base. With `taxable`, it is income in the year it is received instead. With `exempt`, neither applies, which was the old behaviour and counts the benefit twice.
- **DSCR.** Every year with debt service gets a DSCR, including the commissioning year before any revenue. That year is negative or low. `min_dscr_all` and `avg_dscr` include it. `min_dscr` (the covenant test) and the covenant breaches look at operating years only. `avg_dscr_operating` is the operating-years average.
- **End of contract.** When the contract ends, the plant is sold or handed over at its residual value (`residual_value_method = linear_life`). That value is core CAPEX × remaining share of a 20-year technical life × `residual_value_capture` (default 50%). The sale is taxed against the remaining tax book value. The funded working capital and liquidity reserve are released, overhead stops, and nothing happens after that year.
- **Monte Carlo.** It varies electricity price, gas price, CAPEX, COP, full-load hours, grant rate, O&M (`opex_uncertainty_factor`), the loan interest rate and inflation. A variable is on whenever its input carries a low/high range. Electricity and gas are drawn with a 0.6 correlation by default. All other inputs stay at their values.

## Licence

Copyright © 2026 Konstantinos Konstantinidis. All rights reserved. The code is public for viewing only; see [LICENSE](LICENSE). Bundled third-party files (Chart.js, jsPDF) keep their own MIT licences under `webapp/static/vendor/`.
