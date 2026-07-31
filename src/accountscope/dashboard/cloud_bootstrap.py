"""Start the API inside Streamlit Community Cloud's single app process."""

from __future__ import annotations

import os
import threading
import time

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


def bootstrap_cloud() -> None:
    """No-op locally; on Community Cloud, launch the colocated API once."""
    if not _copy_cloud_secrets():
        return

    _start_api_once()
    for _ in range(40):
        try:
            if httpx.get(
                f"http://127.0.0.1:{_api_port()}/health/live", timeout=0.25
            ).is_success:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.1)
