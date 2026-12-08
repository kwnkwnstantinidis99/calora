<p align="center">
  <img src="webapp/static/brand/calora-mark.svg" width="96" alt="Calora logo">
</p>

<h1 align="center">Calora</h1>

<p align="center"><b>Is this heat pump worth building?</b><br>Feasibility studio for industrial heat pumps sold as heat-as-a-service.</p>

![Calora overview](docs/overview-light.png)

A financial feasibility model for an industrial heat pump sold under a shared-savings (heat-as-a-service) contract, with a signed-in web app on top.

The provider finances, installs and owns the heat pump. The customer replaces gas-boiler heat and pays the provider a share of the energy-cost saving. The model tests whether the project is viable for both an investor (IRR above the hurdle rate, positive NPV) and a lender (DSCR above the covenant in every year).

All input values are illustrative demonstration values (a 1.5 MW small case and a 4 MW large case), not data from any real project.

## Screenshots

| | |
|---|---|
| ![Sign-in](docs/login.png) | ![Overview, dark mode](docs/overview-dark.png) |
| ![All assumptions drawer](docs/assumptions.png) | ![Break-even analysis](docs/break-even.png) |

![Subsidy matrix: grant rate × heat-pump size](docs/subsidy-matrix.png)

## Features

- Year-by-year cash flow: energy, shared savings, depreciation, tax, debt service, cash balance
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

## Licence

Copyright © 2026 Konstantinos Konstantinidis. All rights reserved. The code is public for viewing only; see [LICENSE](LICENSE). Bundled third-party files (Chart.js, jsPDF) keep their own MIT licences under `webapp/static/vendor/`.
