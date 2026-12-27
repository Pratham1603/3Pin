import streamlit as st

from ui.api_client import ApiClientError, ThreePinClient


def render_setup_tab(client: ThreePinClient) -> None:
    """Show local agent installation and sign-in guidance without invoking auth."""
    st.subheader("Agent readiness")
    cache_key = "agent_readiness_status"
    if st.button("Refresh checks", key="refresh_agent_status"):
        st.session_state.pop(cache_key, None)
    if cache_key not in st.session_state:
        try:
            st.session_state[cache_key] = client.agent_status()
        except ApiClientError as exc:
            st.error(exc.message)
            return
    statuses = st.session_state[cache_key]

    if not statuses:
        st.info("No agents are registered.")
        return

    for agent in statuses:
        with st.container(border=True):
            st.markdown(f"### {agent.get('display_name', agent['name'])}")
            installed_col, login_col, works_col = st.columns(3)
            with installed_col:
                st.markdown("**Installed**")
                if agent.get("installed"):
                    st.success(agent.get("version") or "Yes")
                else:
                    st.error("No")
                    if agent.get("install_error"):
                        st.caption(agent["install_error"])

            with login_col:
                st.markdown("**Logged in**")
                logged_in = agent.get("logged_in")
                if logged_in is True:
                    st.success("Yes")
                elif logged_in is False:
                    st.error("No")
                else:
                    st.info("Check manually")
                if agent.get("login_hint"):
                    st.caption(agent["login_hint"])

            with works_col:
                st.markdown("**Works**")
                if agent.get("works") == "passed":
                    st.success("Yes")
                elif agent.get("works") == "failed":
                    st.error(agent.get("work_error") or "Test failed")
                else:
                    st.info("Not tested")
                    st.caption(
                        "Start a thread in your sandbox workspace to verify a live run."
                    )
