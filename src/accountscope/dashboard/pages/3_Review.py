"""Screen 3 — human review.

The three-way split the spec asks for: verified facts, inferences, and gaps.
Each claim shows the source it came from and any change the evidence validator
made to it, so approving is an informed decision rather than a rubber stamp.
"""

from __future__ import annotations

from typing import Any

import streamlit as st

from accountscope.dashboard.api_client import ApiError
from accountscope.dashboard.common import (
    CONFIDENCE_ICONS,
    REVIEW_ICONS,
    get_client,
    page_setup,
    render_sidebar,
    run_warning_banner,
    select_run,
    selected_run_id,
    show_api_error,
)

page_setup("Review Research", "🔬")
render_sidebar()

client = get_client()

try:
    runs = client.list_runs(limit=50)
except ApiError as exc:
    show_api_error(exc)
    st.stop()

if not runs:
    st.info("No research runs yet. Start one from the **Research** page.")
    st.stop()

run_ids = [r["run_id"] for r in runs]
current = selected_run_id()
index = run_ids.index(current) if current in run_ids else 0
labels = {
    r["run_id"]: (
        f"{r['account']['company_name'] if r['account'] else r['account_id']} — "
        f"{r['status']} — {r['created_at'][:16].replace('T', ' ')}"
    )
    for r in runs
}

run_id = st.selectbox(
    "Research run", options=run_ids, index=index, format_func=lambda rid: labels[rid]
)
if run_id is None:
    st.stop()
select_run(run_id)

try:
    run = client.get_run(run_id)
except ApiError as exc:
    show_api_error(exc)
    st.stop()

company = run["account"]["company_name"] if run["account"] else run["account_id"]
st.subheader(company)

if run["status"] == "failed":
    st.error(run["error"] or "This run failed.")
    run_warning_banner(run)
    st.caption("Re-run it from the **Research** page once the problem is resolved.")
    st.stop()

metrics = st.columns(5)
metrics[0].metric("Sources used", run["source_count"])
metrics[1].metric("Signals", len(run["signals"]))
metrics[2].metric("Pending", run["pending_signal_count"])
metrics[3].metric("Approved", run["approved_signal_count"])
metrics[4].metric("Time", f"{run['timings']['total_ms'] / 1000:.1f}s")

run_warning_banner(run)


def source_lookup(run_data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {s["source_id"]: s for s in run_data["sources"]}


sources = source_lookup(run)


def render_signal(signal: dict[str, Any], marker: str) -> None:
    """One reviewable claim: the statement, its evidence, and the three actions."""
    signal_id = signal["signal_id"]
    reviewed = signal["review_status"] != "pending"

    with st.container(border=True):
        head = st.columns([6, 2, 2])
        head[0].markdown(f"{marker} **{signal['final_statement']}**")
        head[1].markdown(CONFIDENCE_ICONS.get(signal["confidence"], signal["confidence"]))
        head[2].markdown(REVIEW_ICONS.get(signal["review_status"], signal["review_status"]))

        st.caption(f"Category: {signal['signal_label']}")

        for source_id in signal["source_ids"]:
            source = sources.get(source_id)
            if source:
                st.caption(f"Source [{source_id}]: [{source['title']}]({source['url']})")

        # Anything the validator changed is stated plainly, not hidden.
        for note in signal["validation_notes"]:
            st.caption(f"⚙️ {note}")

        if signal["edited_statement"]:
            st.caption(f"Original wording: “{signal['statement']}”")
        if signal["reviewer_note"]:
            st.caption(f"Reviewer note: {signal['reviewer_note']}")

        actions = st.columns([1, 1, 1, 3])

        if actions[0].button(
            "Approve", key=f"approve-{signal_id}", disabled=reviewed, use_container_width=True
        ):
            _review(signal_id, "approved")

        if actions[1].button(
            "Reject", key=f"reject-{signal_id}", disabled=reviewed, use_container_width=True
        ):
            _review(signal_id, "rejected")

        with actions[2].popover("Edit", disabled=reviewed, use_container_width=True):
            new_text = st.text_area(
                "Corrected statement",
                value=signal["final_statement"],
                key=f"text-{signal_id}",
            )
            note = st.text_input("Why?", key=f"note-{signal_id}")
            if st.button("Save edit", key=f"save-{signal_id}", type="primary"):
                _review(signal_id, "edited", edited_statement=new_text, note=note)


def _review(signal_id: str, decision: str, **kwargs: str) -> None:
    try:
        client.review_signal(run_id, signal_id, decision, **kwargs)
    except ApiError as exc:
        show_api_error(exc)
        return
    st.rerun()


facts = [s for s in run["signals"] if s["classification"] == "verified_fact"]
inferences = [s for s in run["signals"] if s["classification"] == "inference"]
gaps = run["brief"]["research_gaps"] if run["brief"] else []

st.markdown("### ✓ Verified facts")
st.caption("Stated directly by a source, and checked against that source's text.")
if facts:
    for signal in facts:
        render_signal(signal, "✓")
else:
    st.info("No verified facts survived evidence validation for this run.")

st.markdown("### ! Inferences")
st.caption("Conclusions the sources support but do not state outright.")
if inferences:
    for signal in inferences:
        render_signal(signal, "!")
else:
    st.info("No inferences were drawn.")

st.markdown("### ? Research gaps")
st.caption("What could not be verified from the sources that were retrieved.")
if gaps:
    for gap in gaps:
        st.markdown(f"? {gap}")
else:
    st.info("No gaps were recorded.")

if failed := [s for s in run["sources"] if s["fetch_status"] != "ok"]:
    with st.expander(f"{len(failed)} source(s) could not be read"):
        for source in failed:
            st.markdown(f"- [{source['url']}]({source['url']}) — {source['fetch_error']}")

st.divider()

footer = st.columns([2, 2, 4])
if footer[0].button("Approve all pending", use_container_width=True):
    try:
        client.approve_all(run_id)
    except ApiError as exc:
        show_api_error(exc)
    else:
        st.rerun()

if footer[1].button(
    "Go to brief", type="primary", use_container_width=True, disabled=not run["brief"]
):
    st.switch_page("pages/4_Account_Brief.py")

if run["pending_signal_count"]:
    st.caption(
        f"{run['pending_signal_count']} signal(s) still need a decision before "
        "this run can be published."
    )
