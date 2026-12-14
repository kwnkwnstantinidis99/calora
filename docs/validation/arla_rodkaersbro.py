"""Arla Foods Rødkærsbro (2014) run through Calora. Published = IEA HPT Annex 48 Task 2 DK report (Dec 2019), pp. 32-35."""
import os, sys, json
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..'))
from heatpump_model.default_inputs import build_default_inputs
from heatpump_model.engine import run_projection

EUR = 7.45  # DKK per EUR (peg, 2014 average ~7.455)
# --- published
capex_eur, grant_eur = 5_150_000, 1_230_000
hours = 7_800
heat_mw, comp_mw = 3.0, 1.02          # 2 x 1.5 MW heating, 2 x 510 kW compressors
gas_saved = 20_400                    # MWh/yr
net_energy_saved = 16_010             # MWh/yr  => net extra electricity = 4,390 MWh
om_eur_per_mwh = 4.0
savings_pub_eur, payback_pub = 640_000, 6.1
# --- assumed / derived
eff = 0.92                            # gas boiler efficiency (Calora default) -- ASSUMED
heat = gas_saved * eff                # useful heat delivered
flh = heat / (heat_mw * 1000) * 1000  # equivalent full-load hours
cop_heat = heat_mw / comp_mw          # heating COP from the published nameplate
elec_gross = heat / cop_heat
elec_net = gas_saved - net_energy_saved
avoided_chiller = elec_gross - elec_net   # cooling side replaces old chiller electricity
gas_price = 0.03175 * 1000 * EUR      # Eurostat nrg_pc_203, DK 2014 S1/S2 avg, band I4, excl. VAT & recoverable taxes
elec_price = 0.0830 * 1000 * EUR      # Eurostat nrg_pc_205, DK 2014 S1/S2 avg, band IE, excl. VAT & recoverable taxes

def run(gas, elec, label):
    ov = {
        "thermal_capacity_kw": heat_mw * 1000, "equivalent_full_load_hours": flh, "system_cop": cop_heat,
        "baseline_heating_efficiency": eff, "electricity_price": elec, "baseline_fuel_price": gas,
        "electricity_price_escalation": 0.0, "fuel_price_escalation": 0.0,
        "gas_price_path": "constant_rate", "gas_price_co2_tax_path": 0, "baseline_price_basis": "full_indexation",
        "genuinely_avoidable_baseline_nonfuel_costs": avoided_chiller * elec,
        "provider_paid_maintenance_cost": om_eur_per_mwh * heat * EUR, "provider_paid_repair_reserve_cost": 0.0,
        "provider_paid_insurance_cost": 0.0, "corporate_overhead": 0.0,
        "capex_equipment": capex_eur * EUR, "capex_installation_integration": 0.0, "contingency_rate": 0.0,
        "company_setup_costs": 0.0, "financing_fees_rate": 0.0,
        "grant_eligible_cost": capex_eur * EUR, "grant_rate": grant_eur / capex_eur, "grant_expected": 1,
        "grant_payment_delay_months": 0, "commissioning_delay_months": 0,
        # owner's view: Arla keeps 100% of the saving, no loan (financing not published)
        "savings_share_tier1": 1.0, "savings_share_tier2": 1.0, "savings_share_tier1_years": 1,
        "contract_duration_years": 15, "analysis_horizon_years": 15,
        "loan_amount": 0.0, "equity_contribution": (capex_eur - grant_eur) * EUR, "loan_tenor_years": 1,
        "corporate_tax_rate": 0.245,   # DK 2014
    }
    inp = build_default_inputs().with_overrides(ov)
    r = run_projection(inp)
    p1 = r.periods[1]
    saving_eur = p1.savings_before_fee / EUR
    out = {"case": label, "gas_DKK_MWh": round(gas), "elec_DKK_MWh": round(elec),
           "heat_MWh": round(heat), "flh": round(flh), "cop_heat": round(cop_heat, 2),
           "elec_gross_MWh": round(elec_gross), "elec_net_MWh": round(elec_net),
           "gas_saved_calora_MWh": round(p1.baseline_fuel_consumption_mwh),
           "energy_cost_saving_EUR": round(saving_eur), "published_EUR": savings_pub_eur,
           "simple_payback_yrs": round((capex_eur - grant_eur) / saving_eur, 2), "published_payback": payback_pub,
           "npv_post_grant_mDKK": round(r.project_npv_post_grant / 1e6, 2),
           "irr_post_grant_real": r.project_irr_post_grant.value, "irr_pre_grant_real": r.project_irr_pre_grant.value,
           "residual_mDKK": round(r.residual_value / 1e6, 2)}
    return out

res = [run(gas_price, elec_price, "Eurostat 2014 prices")]
# gas price that reproduces the published saving, holding Eurostat electricity
need = (savings_pub_eur * EUR + om_eur_per_mwh * 0 + elec_net * elec_price) / gas_saved
res.append(run(need, elec_price, "gas price calibrated to published saving"))
print(json.dumps(res, indent=1))
