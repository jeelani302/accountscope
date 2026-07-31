"""AccountScope dashboard — landing page.

Run with:  streamlit run src/accountscope/dashboard/app.py
"""

from __future__ import annotations

import streamlit as st

from accountscope.dashboard.api_client import ApiError
from accountscope.dashboard.cloud_bootstrap import bootstrap_cloud
from accountscope.dashboard.common import get_client, render_sidebar

st.set_page_config(page_title="AccountScope", page_icon="🔭", layout="wide")
bootstrap_cloud()

st.title("🔭 AccountScope")
render_sidebar()

st.markdown(
    """
Evidence-backed account research for e-commerce GTM teams.

Import your account list, research an account against public web sources,
review every extracted signal, then publish only what you approved.
"""
)

try:
    accounts = get_client().list_accounts()
    runs = get_client().list_runs(limit=100)
except ApiError as exc:
    st.error(exc.message)
    st.caption("Start the API with: `uvicorn accountscope.api.app:app --reload`")
    st.stop()

published = [r for r in runs if r["is_published"]]
minutes_saved = sum(r["time_saved_minutes"] for r in runs if r["status"] == "completed")

col1, col2, col3, col4 = st.columns(4)
col1.metric("Accounts", len(accounts))
col2.metric("Research runs", len(runs))
col3.metric("Published", len(published))
col4.metric("Time saved", f"{minutes_saved / 60:.1f} h")

st.caption(
    "Time saved compares each completed run against a "
    "manual-research baseline set in configuration."
)

st.divider()

if not accounts:
    st.info("No accounts yet. Open **Account Queue** and import them from your sheet.")
else:
    pending = [a for a in accounts if a["research_status"] == "pending"]
    awaiting_review = [a for a in accounts if a["research_status"] == "researched"]

    if pending:
        st.markdown(f"**{len(pending)} account(s) waiting to be researched.**")
    if awaiting_review:
        st.markdown(f"**{len(awaiting_review)} account(s) waiting for your review.**")
    if not pending and not awaiting_review:
        st.success("Every account has been researched and reviewed.")

st.divider()
st.markdown(
    """
### How it works

1. **Account Queue** — import accounts from your sheet and pick one.
2. **Research** — choose the signal categories, then run it.
3. **Review** — approve, edit or reject each signal. Facts, inferences and gaps
   are shown separately, and every claim links to the source it came from.
4. **Account Brief** — read the finished brief and publish it to the sheet.
5. **Run History** — see what ran, how long it took, and what was published.
"""
)
