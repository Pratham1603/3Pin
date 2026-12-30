from typing import Any

import streamlit as st

from ui.api_client import ApiClientError, ThreePinClient
from ui.components.setup_view import render_setup_tab


def _finish_wizard(saved: dict[str, Any]) -> None:
    roots = saved.get("allowed_workspace_roots") or []
    if roots:
        st.session_state["default_workspace"] = roots[0]
    st.session_state.pop("wizard_pending_roots", None)
    st.session_state.pop("wizard_broad_warning", None)
    st.session_state.pop("agent_readiness_status", None)
    st.rerun()


def render_first_run_wizard(
    client: ThreePinClient, config: dict[str, Any]
) -> None:
    """Guide first-run users through folder selection and agent readiness."""
    st.title("3PIN")
    st.subheader("First-run setup")
    st.write(
        "Choose the local folders 3PIN may work in. "
        "Pick specific project or sandbox folders; nothing is selected by default."
    )

    existing_roots = list(config.get("allowed_workspace_roots") or [])
    with st.form("first_run_wizard_form"):
        raw_folders = st.text_area(
            "Allowed folders (one per line)",
            value="\n".join(existing_roots),
            placeholder="C:\\Users\\you\\sandbox",
            help=(
                "Each folder must already exist. 3PIN stores this list in the "
                "data directory, never in the repository."
            ),
        )
        submitted = st.form_submit_button("Save folders", type="primary")

    if submitted:
        roots = [line.strip() for line in raw_folders.splitlines() if line.strip()]
        if not roots:
            st.error("Choose at least one allowed folder.")
        else:
            try:
                saved = client.save_config(roots, confirm_broad_roots=False)
            except ApiClientError as exc:
                if exc.status_code == 409:
                    st.session_state["wizard_pending_roots"] = roots
                    st.session_state["wizard_broad_warning"] = exc.message
                else:
                    st.error(exc.message)
            else:
                _finish_wizard(saved)

    pending_roots = st.session_state.get("wizard_pending_roots")
    broad_warning = st.session_state.get("wizard_broad_warning")
    if pending_roots and broad_warning:
        st.warning(broad_warning)
        if st.button("Save broad folders anyway", key="wizard_confirm_broad"):
            try:
                saved = client.save_config(
                    list(pending_roots), confirm_broad_roots=True
                )
            except ApiClientError as exc:
                st.error(exc.message)
            else:
                _finish_wizard(saved)

    st.divider()
    render_setup_tab(client)
