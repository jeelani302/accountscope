"""Shared dashboard helpers: the client, the status strip, and formatting."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any

import streamlit as st

from accountscope.config import get_settings
from accountscope.dashboard.api_client import ApiClient, ApiError
from accountscope.dashboard.cloud_bootstrap import bootstrap_cloud

STATUS_ICONS = {
    "pending": "⚪",
    "researching": "🔄",
    "researched": "🟡",
    "reviewed": "🟢",
    "published": "✅",
    "failed": "🔴",
}

CONFIDENCE_ICONS = {"high": "🟢 High", "medium": "🟡 Medium", "low": "🔴 Low"}

REVIEW_ICONS = {
    "pending": "⏳ Pending",
    "approved": "✅ Approved",
    "edited": "📝 Edited",
    "rejected": "❌ Rejected",
}


def _status_icon(healthy: bool, required: bool) -> str:
    if healthy:
        return "✅"
    return "❌" if required else "⚠️"


def get_client() -> ApiClient:
    # Community Cloud runs the API in this same process. Always use the IPv4
    # loopback there; ``localhost`` may resolve to IPv6 while Uvicorn is bound
    # to 127.0.0.1.
    if os.getenv("ACCOUNTSCOPE_ENV") == "streamlit-cloud":
        port = os.getenv("ACCOUNTSCOPE_API_PORT", "8000")
        return ApiClient(f"http://127.0.0.1:{port}")
    return ApiClient(get_settings().api_base_url)


def page_setup(title: str, icon: str = "🔭") -> None:
    st.set_page_config(page_title=f"{title} · AccountScope", page_icon=icon, layout="wide")

    # Every page bootstraps, not just the entry point. Streamlit runs only the
    # selected page's script, so opening or refreshing a sub-page directly —
    # or the hosted app waking on one — would otherwise leave the colocated API
    # unstarted and the hosted secrets unapplied. The call is cached, so
    # repeating it costs nothing.
    bootstrap_cloud()

    st.title(f"{icon} {title}")


def render_sidebar() -> None:
    """Integration status, so a misconfiguration is visible before it bites."""
    with st.sidebar:
        st.markdown("### System status")

        # Clicking already triggers a rerun; on that rerun this returns True,
        # so the value is used directly rather than calling st.rerun() again.
        refresh_clicked = st.button("Refresh status", use_container_width=True)

        try:
            status = get_client().integrations(force_refresh=refresh_clicked)
        except ApiError as exc:
            st.error(f"API unavailable\n\n{exc.message}")
            st.caption("Start it with: `uvicorn accountscope.api.app:app --reload`")
            return

        for integration in status["integrations"]:
            # An optional integration being down is a note, not a failure.
            icon = _status_icon(integration["healthy"], integration["required"])
            st.markdown(f"{icon} **{integration['name']}**")
            st.caption(integration["detail"])

        if not status["ready"]:
            st.warning("Some required integrations are unavailable.")

        st.divider()
        st.caption(f"API: {get_settings().api_base_url}")


def show_api_error(exc: ApiError) -> None:
    """Render a failure the way the spec describes: plainly, with a next step."""
    st.error(exc.message)
    if exc.detail and exc.detail != exc.message:
        with st.expander("Technical detail"):
            st.code(exc.detail)


def relative_time(iso_timestamp: str | None) -> str:
    if not iso_timestamp:
        return "—"
    try:
        moment = datetime.fromisoformat(iso_timestamp)
    except ValueError:
        return iso_timestamp

    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    delta = datetime.now(UTC) - moment

    if delta.days > 1:
        return f"{delta.days} days ago"
    if delta.days == 1:
        return "yesterday"
    hours = delta.seconds // 3600
    if hours >= 1:
        return f"{hours}h ago"
    minutes = delta.seconds // 60
    return f"{minutes}m ago" if minutes >= 1 else "just now"


def format_duration(milliseconds: int) -> str:
    seconds = milliseconds / 1000
    if seconds < 60:
        return f"{seconds:.1f}s"
    return f"{int(seconds // 60)}m {int(seconds % 60)}s"


def selected_run_id() -> str | None:
    value = st.session_state.get("selected_run_id")
    return str(value) if value else None


def select_run(run_id: str) -> None:
    st.session_state["selected_run_id"] = run_id


def run_warning_banner(run: dict[str, Any]) -> None:
    """Non-fatal problems the user should know shaped the result."""
    for warning in run.get("warnings", []):
        st.warning(warning, icon="⚠️")
    if run.get("publish_error"):
        st.error(run["publish_error"], icon="📄")
