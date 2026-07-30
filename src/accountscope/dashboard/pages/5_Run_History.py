"""Screen 5 — run history: what ran, how long it took, and what happened to it."""

from __future__ import annotations

import streamlit as st

from accountscope.dashboard.api_client import ApiError
from accountscope.dashboard.common import (
    format_duration,
    get_client,
    page_setup,
    relative_time,
    render_sidebar,
    select_run,
    show_api_error,
)

page_setup("Run History", "🕓")
render_sidebar()

client = get_client()

try:
    runs = client.list_runs(limit=100)
except ApiError as exc:
    show_api_error(exc)
    st.stop()

if not runs:
    st.info("No research runs yet.")
    st.stop()

completed = [r for r in runs if r["status"] == "completed"]
failed = [r for r in runs if r["status"] == "failed"]
published = [r for r in runs if r["is_published"]]

metrics = st.columns(5)
metrics[0].metric("Total runs", len(runs))
metrics[1].metric("Succeeded", len(completed))
metrics[2].metric("Failed", len(failed))
metrics[3].metric("Published", len(published))
metrics[4].metric(
    "Median latency",
    format_duration(
        sorted(r["timings"]["total_ms"] for r in completed)[len(completed) // 2]
    )
    if completed
    else "—",
)

st.caption(
    "Every run is recorded: which model produced it, which sources it used, how "
    "long each stage took, whether a human approved it, and whether it reached the sheet."
)

st.divider()

for run in runs:
    company = run["account"]["company_name"] if run["account"] else run["account_id"]
    icon = {"completed": "✅", "failed": "❌", "running": "🔄"}.get(run["status"], "⚪")
    review_state = (
        "published" if run["is_published"]
        else ("reviewed" if run["is_reviewed"] else f"{run['pending_signal_count']} pending")
    )

    with st.expander(
        f"{icon} {company} · {relative_time(run['created_at'])} · "
        f"{format_duration(run['timings']['total_ms'])} · {review_state}"
    ):
        left, right = st.columns(2)

        with left:
            st.markdown("**Run**")
            st.caption(f"Run ID: `{run['run_id']}`")
            st.caption(f"Request ID: `{run['request_id']}`")
            st.caption(f"Model: {run['model_name']}")
            st.caption(f"Categories: {', '.join(run['signal_categories']) or '—'}")
            st.caption(
                f"Sources: {run['source_count']} used, {run['failed_source_count']} failed"
            )

        with right:
            st.markdown("**Stage latency**")
            timings = run["timings"]
            for label, key in (
                ("Search", "search_ms"),
                ("Fetch", "fetch_ms"),
                ("Extract", "extract_ms"),
                ("Brief", "brief_ms"),
                ("Total", "total_ms"),
            ):
                st.caption(f"{label}: {format_duration(timings[key])}")

        if run["error"]:
            st.error(run["error"])
        for warning in run["warnings"]:
            st.warning(warning, icon="⚠️")
        if run["publish_error"]:
            st.error(f"Publish failed: {run['publish_error']}")

        st.caption(
            f"Signals: {len(run['signals'])} extracted · "
            f"{run['approved_signal_count']} approved · "
            f"{run['pending_signal_count']} pending"
        )
        if run["is_published"]:
            st.caption(f"Published {relative_time(run['published_at'])}")

        buttons = st.columns([1, 1, 4])
        if buttons[0].button("Review", key=f"review-{run['run_id']}", use_container_width=True):
            select_run(run["run_id"])
            st.switch_page("pages/3_Review.py")
        if buttons[1].button(
            "Brief",
            key=f"brief-{run['run_id']}",
            disabled=not run["brief"],
            use_container_width=True,
        ):
            select_run(run["run_id"])
            st.switch_page("pages/4_Account_Brief.py")
