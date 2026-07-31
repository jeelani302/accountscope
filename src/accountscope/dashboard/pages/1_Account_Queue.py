"""Screen 1 — the account queue imported from the sheet."""

from __future__ import annotations

import streamlit as st

from accountscope.dashboard.api_client import ApiError
from accountscope.dashboard.common import (
    STATUS_ICONS,
    get_client,
    page_setup,
    relative_time,
    render_sidebar,
    select_run,
    show_api_error,
)

page_setup("Account Queue", "📋")
render_sidebar()

client = get_client()

col_import, col_refresh, _ = st.columns([1, 1, 4])
if col_import.button("Import from sheet", type="primary", use_container_width=True):
    try:
        result = client.import_accounts()
        st.success(f"Imported {result['imported']} account(s) from the {result['provider']} sheet.")
    except ApiError as exc:
        show_api_error(exc)

if col_refresh.button("Refresh", use_container_width=True):
    st.rerun()

with st.expander("Add an account"):
    st.caption(
        "Adds the company to the queue and to the sheet behind it. "
        "Adding a domain that is already listed updates it instead of duplicating it."
    )
    with st.form("add_account", clear_on_submit=True):
        left, right = st.columns(2)
        new_name = left.text_input("Company name", placeholder="Zara")
        new_domain = left.text_input("Company domain", placeholder="zara.com")
        new_persona = right.text_input("Target persona", placeholder="Head of Logistics")
        new_region = right.text_input("Region", placeholder="Spain")
        new_owner = right.text_input("Owner", placeholder="Your name")

        if st.form_submit_button("Add account", type="primary"):
            if not new_name.strip() or not new_domain.strip():
                st.error("Company name and domain are both required.")
            else:
                try:
                    added = client.add_account(
                        {
                            "company_name": new_name,
                            "company_domain": new_domain,
                            "target_persona": new_persona,
                            "region": new_region or None,
                            "owner": new_owner or None,
                        }
                    )
                except ApiError as exc:
                    show_api_error(exc)
                else:
                    st.success(
                        f"Added {added['company_name']} ({added['company_domain']})."
                    )
                    st.rerun()

try:
    accounts = client.list_accounts()
except ApiError as exc:
    show_api_error(exc)
    st.stop()

if not accounts:
    st.info(
        "No accounts yet. Click **Import from sheet** to load them. "
        "With the CSV provider a starter list is created for you at `data/sheets/accounts.csv`."
    )
    st.stop()

status_filter = st.multiselect(
    "Filter by status",
    options=sorted({a["research_status"] for a in accounts}),
    default=[],
)
visible = [a for a in accounts if not status_filter or a["research_status"] in status_filter]

st.caption(f"{len(visible)} of {len(accounts)} accounts")

header = st.columns([3, 2, 2, 2, 2, 3])
for column, label in zip(
    header, ["Account", "Owner", "Persona", "Status", "Last researched", ""], strict=True
):
    column.markdown(f"**{label}**")

for account in visible:
    row = st.columns([3, 2, 2, 2, 2, 3])

    row[0].markdown(f"**{account['company_name']}**  \n`{account['company_domain']}`")
    row[1].write(account["owner"] or "—")
    row[2].write(account["target_persona"] or "—")
    row[3].write(
        f"{STATUS_ICONS.get(account['research_status'], '⚪')} {account['research_status']}"
    )
    row[4].write(relative_time(account["last_researched_at"]))

    actions = row[5].columns(3)
    account_id = account["account_id"]
    has_run = bool(account["latest_run_id"])

    # A failed account gets "Retry"; anything already researched gets "Research again".
    research_label = (
        "Retry" if account["research_status"] == "failed"
        else ("Re-run" if has_run else "Research")
    )
    if actions[0].button(research_label, key=f"research-{account_id}", use_container_width=True):
        st.session_state["research_account_id"] = account_id
        st.switch_page("pages/2_Research.py")

    if actions[1].button(
        "Results", key=f"view-{account_id}", disabled=not has_run, use_container_width=True
    ):
        select_run(str(account["latest_run_id"]))
        st.switch_page("pages/3_Review.py")

    if actions[2].button(
        "Brief", key=f"brief-{account_id}", disabled=not has_run, use_container_width=True
    ):
        select_run(str(account["latest_run_id"]))
        st.switch_page("pages/4_Account_Brief.py")

st.divider()
st.caption(
    "  ".join(f"{icon} {name}" for name, icon in STATUS_ICONS.items())
)
