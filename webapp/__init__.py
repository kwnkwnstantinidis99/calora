"""Web application around the heat pump feasibility model.

The web layer never re-implements a financial formula. Every number it
shows comes from ``heatpump_model.engine.run_projection`` (and the
existing ``funding_gap`` helpers), called with the base input set from
``heatpump_model.default_inputs`` plus the user's overrides.
"""
