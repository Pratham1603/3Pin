from typing import Any

import streamlit as st

from ui.api_client import ThreePinClient, ApiClientError


def render_changes_tab(client: ThreePinClient, thread: dict[str, Any]) -> None:
    """Render the read-only git diff and untracked files for the active thread."""
    thread_id = thread["id"]
    cache_key = (thread_id, thread.get("status"), str(thread.get("updated_at")))
    diff_cache: dict[str, tuple[tuple[Any, ...], dict[str, Any]]] = st.session_state.setdefault(
        "diff_cache", {}
    )

    header_col, refresh_col = st.columns([5, 1])
    with header_col:
        st.caption(f"Workspace: `{thread.get('workspace', '.')}`")
    with refresh_col:
        if st.button("Refresh", key=f"refresh_diff_{thread_id}", use_container_width=True):
            diff_cache.pop(thread_id, None)
            st.rerun()

    cached = diff_cache.get(thread_id)
    if cached is not None and cached[0] == cache_key:
        data = cached[1]
    else:
        try:
            data = client.get_diff(thread_id)
        except ApiClientError as exc:
            st.error(exc.message)
            return
        diff_cache[thread_id] = (cache_key, data)

    if not data.get("is_git_repo"):
        st.info("This project folder is not a git repository.")
        return

    if data.get("truncated"):
        st.warning("Diff output was truncated because it exceeded the display limit.")

    diff_text = data.get("diff") or ""
    if diff_text:
        st.code(diff_text, language="diff")
    else:
        st.info("No tracked changes in the working tree.")

    untracked = data.get("untracked_files") or []
    if untracked:
        st.subheader("Untracked files")
        previews = data.get("untracked_previews") or {}
        skipped = data.get("untracked_skipped") or {}
        for path in untracked:
            if path in previews:
                with st.expander(path, expanded=False):
                    st.code(previews[path], language=None)
            else:
                st.markdown(f"- `{path}`")
                if path in skipped:
                    st.caption(skipped[path])
    else:
        st.caption("No untracked files.")
