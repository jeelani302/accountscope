"""Screen 4 — the finished brief, plus publishing and CSV export."""

from __future__ import annotations

import streamlit as st

from accountscope.dashboard.api_client import ApiError
from accountscope.dashboard.common import (
    CONFIDENCE_ICONS,
    get_client,
    page_setup,
    render_sidebar,
    run_warning_banner,
    select_run,
    selected_run_id,
    show_api_error,
)

page_setup("Account Brief", "📄")
render_sidebar()

client = get_client()

try:
    runs = [r for r in client.list_runs(limit=50) if r["status"] == "completed"]
except ApiError as exc:
    show_api_error(exc)
    st.stop()

if not runs:
    st.info("No completed research runs yet.")
    st.stop()

run_ids = [r["run_id"] for r in runs]
current = selected_run_id()
index = run_ids.index(current) if current in run_ids else 0
labels = {
    r["run_id"]: (r["account"]["company_name"] if r["account"] else r["account_id"])
    + f" — {r['created_at'][:10]}"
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

brief = run["brief"]
if not brief:
    st.warning("This run has no brief.")
    st.stop()

account = run["account"] or {}
st.subheader(account.get("company_name", run["account_id"]))
st.caption(
    f"{account.get('company_domain', '')} · target persona: "
    f"{account.get('target_persona') or 'not specified'}"
)

header = st.columns(4)
header[0].metric("Overall confidence", CONFIDENCE_ICONS.get(brief["overall_confidence"], "—"))
header[1].metric("Approved signals", run["approved_signal_count"])
header[2].metric("Sources", run["source_count"])
header[3].metric("Time saved", f"{run['time_saved_minutes']:.0f} min")

run_warning_banner(run)

st.markdown("### Company summary")
st.write(brief["company_summary"] or "_No summary was produced._")

approved = [s for s in run["signals"] if s["review_status"] in ("approved", "edited")]
st.markdown("### Relevant signals")
if approved:
    for signal in approved:
        urls = [
            s["url"] for s in run["sources"] if s["source_id"] in signal["source_ids"]
        ]
        links = " ".join(f"[[{i + 1}]]({url})" for i, url in enumerate(urls))
        marker = "✓" if signal["classification"] == "verified_fact" else "!"
        st.markdown(
            f"{marker} {signal['final_statement']} "
            f"*({signal['signal_label']}, {signal['confidence']})* {links}"
        )
else:
    st.info(
        "No signals have been approved yet. Approve them on the **Review** page "
        "before publishing."
    )

st.markdown("### Possible operational implications")
for item in brief["possible_operational_implications"] or ["_None recorded._"]:
    st.markdown(f"- {item}")

st.markdown("### Recommended conversation angle")
st.write(brief["recommended_conversation_angle"] or "_None recorded._")

st.markdown("### Discovery questions")
for question in brief["discovery_questions"] or ["_None recorded._"]:
    st.markdown(f"- {question}")

st.markdown("### Missing information")
for gap in brief["research_gaps"] or ["_None recorded._"]:
    st.markdown(f"- {gap}")

with st.expander(f"Sources ({len(run['sources'])})"):
    for source in run["sources"]:
        status = "✅" if source["fetch_status"] == "ok" else "❌"
        st.markdown(
            f"{status} **[{source['source_id']}]** [{source['title'] or source['url']}]"
            f"({source['url']}) — {source['source_type']}"
        )
        if source["fetch_error"]:
            st.caption(source["fetch_error"])

st.divider()

actions = st.columns([2, 2, 4])

publish_disabled = run["approved_signal_count"] == 0
if actions[0].button(
    "Publish to sheet",
    type="primary",
    disabled=publish_disabled,
    use_container_width=True,
    help=(
        "Approve a signal first." if publish_disabled
        else "Writes only the signals you approved."
    ),
):
    try:
        client.publish(run_id)
    except ApiError as exc:
        show_api_error(exc)
        # Publishing and research are separate operations, so a failure here
        # never costs the research.
        st.caption("The research run is safe. You can retry publishing without re-running it.")
    else:
        st.success("Published. Only approved signals were written to the sheet.")
        st.rerun()

try:
    csv_text = client.export_csv(run_id)
except ApiError:
    csv_text = ""

if csv_text:
    actions[1].download_button(
        "Export CSV",
        data=csv_text,
        file_name=f"accountscope-{run_id}.csv",
        mime="text/csv",
        use_container_width=True,
    )

if run["is_published"]:
    st.success(f"Published to the sheet at {run['published_at'][:16].replace('T', ' ')}.")
