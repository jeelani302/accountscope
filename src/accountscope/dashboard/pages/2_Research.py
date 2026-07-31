"""Screen 2 — the structured research form.

Deliberately not a prompt box. The user picks an account and ticks the signal
categories they care about; the queries are built from templates the team can
read and audit.
"""

from __future__ import annotations

import streamlit as st

from accountscope.dashboard.api_client import ApiError
from accountscope.dashboard.common import (
    get_client,
    page_setup,
    render_sidebar,
    select_run,
    show_api_error,
)
from accountscope.models.signal import SignalCategory

page_setup("Research an Account", "🔍")
render_sidebar()

client = get_client()

try:
    accounts = client.list_accounts()
except ApiError as exc:
    show_api_error(exc)
    st.stop()

if not accounts:
    st.info("Import accounts first from the **Account Queue**.")
    st.stop()

by_id = {a["account_id"]: a for a in accounts}
preselected = st.session_state.get("research_account_id")
options = list(by_id)
index = options.index(preselected) if preselected in by_id else 0

account_id = st.selectbox(
    "Account",
    options=options,
    index=index,
    format_func=lambda aid: f"{by_id[aid]['company_name']} ({by_id[aid]['company_domain']})",
)
account = by_id[account_id]

with st.form("research_form"):
    col_left, col_right = st.columns(2)

    with col_left:
        st.text_input("Company name", value=account["company_name"], disabled=True)
        st.text_input("Company domain", value=account["company_domain"], disabled=True)
        persona = st.text_input("Target persona", value=account["target_persona"] or "")
        region = st.text_input("Region", value=account["region"] or "")

    with col_right:
        st.markdown("**Signal categories**")
        # Funding is off by default: it is rarely the reason a logistics team
        # picks up the phone.
        selected = [
            category
            for category in SignalCategory
            if st.checkbox(
                category.label,
                value=category is not SignalCategory.FUNDING,
                key=f"cat-{category.value}",
            )
        ]
        max_sources = st.slider("Maximum sources", min_value=2, max_value=12, value=6)
        force = st.checkbox(
            "Force a fresh run",
            help="Ignore a recent identical run and research again from scratch.",
        )

    submitted = st.form_submit_button("Run research", type="primary", use_container_width=True)

if submitted:
    if not selected:
        st.error("Select at least one signal category.")
        st.stop()

    with st.spinner(
        f"Researching {account['company_name']} — searching, reading sources, "
        "and extracting signals. This runs a local model and can take a minute."
    ):
        try:
            run = client.research(
                account_id,
                {
                    "signal_categories": [c.value for c in selected],
                    "max_sources": max_sources,
                    "region": region or None,
                    "target_persona": persona or None,
                    "force_refresh": force,
                },
            )
        except ApiError as exc:
            show_api_error(exc)
            st.stop()

    select_run(run["run_id"])
    # Held in session state rather than rendered inline. Clicking any button
    # reruns the script with `submitted` back to False, so anything drawn inside
    # this block would vanish on the very rerun that handles the click — which
    # is why a "Review the signals" button drawn here could never navigate.
    st.session_state["last_run"] = run

last_run = st.session_state.get("last_run")

if last_run:
    if last_run["status"] == "failed":
        st.error(last_run["error"] or "The research run failed.")
        st.caption(f"Run {last_run['run_id']} was saved so you can see what happened.")
    else:
        if last_run["was_reused"]:
            st.info(
                "An identical run finished moments ago, so those results were reused. "
                "Tick **Force a fresh run** to research again."
            )
        else:
            st.success(
                f"Found {len(last_run['signals'])} signal(s) from "
                f"{last_run['source_count']} source(s) in "
                f"{last_run['timings']['total_ms'] / 1000:.1f}s."
            )

        for warning in last_run.get("warnings", []):
            st.warning(warning, icon="⚠️")

        if st.button("Review the signals", type="primary"):
            st.switch_page("pages/3_Review.py")
