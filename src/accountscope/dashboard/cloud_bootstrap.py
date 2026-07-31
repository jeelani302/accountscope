"""Start the API inside Streamlit Community Cloud's single app process."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import httpx
import streamlit as st


def _api_port() -> int:
    return int(os.getenv("ACCOUNTSCOPE_API_PORT", "8000"))


def _copy_cloud_secrets() -> bool:
    """Apply hosted secrets before Settings is constructed."""
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    try:
        secret_key = str(st.secrets.get("GEMINI_API_KEY", "")).strip()
    except FileNotFoundError:
        secret_key = ""
    api_key = secret_key or api_key
    if not api_key:
        return False

    if not secret_key and os.getenv("ACCOUNTSCOPE_EMBEDDED_API", "").lower() != "true":
        return False

    # Force the cloud-safe values. ``setdefault`` is not sufficient here because
    # hosted runtimes may preload values from project configuration before the
    # Streamlit script executes.
    os.environ["GEMINI_API_KEY"] = api_key
    os.environ["LLM_PROVIDER"] = "gemini"
    os.environ["API_BASE_URL"] = f"http://127.0.0.1:{_api_port()}"
    os.environ["DATABASE_PATH"] = "/tmp/accountscope.db"
    os.environ["CSV_SHEETS_DIR"] = "/tmp/accountscope-sheets"
    os.environ["ACCOUNTSCOPE_ENV"] = "streamlit-cloud"

    # Settings is process-cached and can be touched by imports during Streamlit
    # startup. Rebuild it after applying hosted secrets and paths.
    from accountscope.config import get_settings

    get_settings.cache_clear()
    return True


def _run_api() -> None:
    import uvicorn

    from accountscope.api.app import create_app

    uvicorn.run(
        create_app(),
        host="127.0.0.1",
        port=_api_port(),
        log_config=None,
        access_log=False,
    )


@st.cache_resource
def _start_api_once() -> threading.Thread:
    thread = threading.Thread(target=_run_api, name="accountscope-api", daemon=True)
    thread.start()
    return thread


def _is_community_cloud() -> bool:
    """Community Cloud checks the repository out under /mount/src."""
    return Path("/mount/src").exists()


def bootstrap_cloud() -> None:
    """No-op locally; on Community Cloud, launch the colocated API once."""
    if not _copy_cloud_secrets():
        if _is_community_cloud():
            # Hosted but unconfigured. Without this the app looks broken for an
            # unrelated reason: no API is started, so every page reports that it
            # cannot reach the API, which says nothing about the actual cause.
            st.error(
                "**This hosted app is not configured yet.**\n\n"
                "Add a `GEMINI_API_KEY` under **Manage app → Settings → Secrets**, "
                "then **Reboot app**. The local model cannot run here, so the "
                "hosted deployment needs a cloud model key to start its API."
            )
            st.stop()
        return

    _start_api_once()
    for _ in range(40):
        try:
            if httpx.get(
                f"http://127.0.0.1:{_api_port()}/health/live", timeout=0.25
            ).is_success:
                _warn_if_api_is_stale()
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.1)


# Routes this dashboard calls that were not in earlier revisions. If the running
# API lacks one, the page code is newer than the server code.
_REQUIRED_ROUTES: tuple[tuple[str, str], ...] = (("post", "/api/v1/accounts"),)


@st.cache_resource
def _warn_if_api_is_stale() -> bool:
    """Detect a colocated API left over from an older revision.

    The API starts once per process and keeps the routes it booted with. If the
    page scripts are reloaded with newer code while that thread survives, the UI
    calls endpoints the server does not have and the user sees a bare 405. This
    turns that into an instruction.
    """
    try:
        paths = httpx.get(
            f"http://127.0.0.1:{_api_port()}/openapi.json", timeout=5.0
        ).json()["paths"]
    except (httpx.HTTPError, KeyError, ValueError):
        return True  # cannot tell; stay quiet rather than cry wolf

    missing = [
        f"{method.upper()} {path}"
        for method, path in _REQUIRED_ROUTES
        if method not in paths.get(path, {})
    ]
    if missing:
        st.warning(
            "**This app is running an older API than its interface** "
            f"(missing {', '.join(missing)}). Some actions will fail with a 405. "
            "Use **Manage app → Reboot app** to pick up the latest code.",
            icon="⚠️",
        )
        return False
    return True
