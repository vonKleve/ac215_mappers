import os

import requests
import streamlit as st

st.set_page_config(page_title="Medical Assistant Agent", layout="centered")

st.title("Medical Assistant Project (MAP)")
st.write("Chat about a synthetic patient's medical record and browse the records. "
         "Answers cite the records they use.")

# FastAPI service in Docker Compose (override with API_BASE_URL, e.g. http://localhost:8000/api/v1)
API_BASE = os.getenv("API_BASE_URL", "http://app:8000/api/v1")

# Everything that belongs to one login. Logging out removes it all, so the next login
# starts with a new chat and reloads the records.
SESSION_KEYS = ("token", "expires_at", "role", "patient_id", "label",
                "messages", "record_types", "records")

RECORD_SERVER_DOWN = "The record server is not available right now. Try again in a minute."

# For calls the backend answers from HAPI. Longer than the backend's own HAPI timeout (15 s),
# so the user sees the backend's error and its trace ID, not our own timeout
RECORD_TIMEOUT_S = 30


def end_session(notice: str | None = None) -> None:
    """Forget the login, the chat and the loaded records, then go back to the login screen."""
    for key in SESSION_KEYS:
        st.session_state.pop(key, None)
    if notice:
        st.session_state.notice = notice
    st.rerun()


def call_api(method: str, path: str, **kwargs) -> requests.Response:
    """Call the backend as the signed-in user; the backend reads the patient from the token."""
    send = requests.get if method == "GET" else requests.post
    response = send(f"{API_BASE}{path}",
                    headers={"X-MAP-Session": st.session_state.token}, **kwargs)
    # 401 means the token is missing or expired, so the user must log in again
    if response.status_code == 401:
        end_session("Your session expired. Log in again.")
    return response


def error_detail(response: requests.Response) -> str:
    """The backend's error message, when it sent one as JSON, with the trace ID that finds the
    request in the logs and traces."""
    if not response.headers.get("content-type", "").startswith("application/json"):
        return ""
    body = response.json()
    detail = str(body.get("detail", ""))
    trace_id = body.get("trace_id") or response.headers.get("X-Trace-ID")
    return f"{detail} (trace ID {trace_id})" if trace_id else detail


def with_trace_id(message: str, response: requests.Response) -> str:
    """Our own message, with the trace ID that finds the request in the logs and traces."""
    trace_id = response.headers.get("X-Trace-ID")
    return f"{message} (trace ID {trace_id})" if trace_id else message


@st.cache_data(ttl=60)
def load_patients() -> list[dict]:
    """Every patient on the record server, with readable labels, for the admin's dropdown."""
    response = requests.get(f"{API_BASE}/auth/patients", timeout=RECORD_TIMEOUT_S)
    response.raise_for_status()
    return response.json()


def log_in(role: str, patient_id: str) -> None:
    """Ask the backend for a session token and keep it, with who is signed in."""
    try:
        response = requests.post(f"{API_BASE}/auth/login",
                                 json={"role": role, "patient_id": patient_id},
                                 timeout=RECORD_TIMEOUT_S)
    except requests.RequestException as error:
        st.error(f"Could not reach the backend: {error}")
        return
    if response.status_code == 404:
        st.error("No patient with this ID.")
        return
    if response.status_code == 503:
        st.error(with_trace_id(RECORD_SERVER_DOWN, response))
        return
    if response.status_code != 200:
        st.error(f"Login failed. Error {response.status_code}: {error_detail(response)}")
        return

    session = response.json()
    for key in ("token", "expires_at", "role", "patient_id", "label"):
        st.session_state[key] = session[key]
    st.session_state.messages = []
    st.session_state.records = {}
    st.session_state.pop("notice", None)
    st.rerun()


def show_login() -> None:
    # Why the user is back here, e.g. an expired session; kept until the next login
    if notice := st.session_state.get("notice"):
        st.warning(notice)

    role = st.radio("Log in as", ["Patient", "Admin"], horizontal=True)
    if role == "Patient":
        patient_id = st.text_input("Patient ID").strip()
    else:
        # An admin can open any patient's record, so they pick from the full list
        try:
            patients = load_patients()
        except requests.HTTPError as error:
            st.error(with_trace_id(RECORD_SERVER_DOWN, error.response)
                     if error.response.status_code == 503
                     else f"Could not load the patient list: {error}")
            return
        except requests.RequestException as error:
            st.error(f"Could not reach the backend: {error}")
            return
        if not patients:
            st.error("There are no patients on the record server. Load them first, see docs/runbooks/local.md.")
            return
        patient = st.selectbox("Patient", patients, format_func=lambda p: p["label"])
        st.caption(f"Patient ID: {patient['patient_id']}")
        patient_id = patient["patient_id"]

    if st.button("Log in", type="primary"):
        if patient_id:
            log_in(role.lower(), patient_id)
        else:
            st.error("Enter your patient ID.")


def show_chat() -> None:
    # A chat input inside a tab stays where it is created, so the messages go in a
    # container above it
    history = st.container()
    prompt = st.chat_input("Ask about this patient's records...")

    with history:
        # Display prior chat messages when the app reruns
        for message in st.session_state.messages:
            with st.chat_message(message["role"]):
                st.markdown(message["content"])

        if not prompt:
            return
        st.session_state.messages.append({"role": "user", "content": prompt})
        with st.chat_message("user"):
            st.markdown(prompt)

        # Send the whole chat; the backend takes the patient from the session token
        with st.chat_message("assistant"):
            with st.spinner("Searching the record..."):
                try:
                    response = call_api("POST", "/me/ask",
                                        json={"messages": st.session_state.messages}, timeout=120)
                    if response.status_code == 200:
                        answer = response.json().get("response", "No response returned.")
                    else:
                        answer = f"Error {response.status_code}: {error_detail(response)}"
                except requests.RequestException as e:
                    answer = f"Failed to connect to backend: {str(e)}"

                st.markdown(answer)

    # Append assistant response to chat history
    st.session_state.messages.append({"role": "assistant", "content": answer})


def get_records(path: str, **params) -> dict | None:
    """GET one of the /me/records endpoints. Shows the error and returns None if it fails."""
    try:
        response = call_api("GET", path, params=params, timeout=RECORD_TIMEOUT_S)
    except requests.RequestException as error:
        st.error(f"Could not reach the backend: {error}")
        return None
    if response.status_code == 503:
        st.error(with_trace_id(RECORD_SERVER_DOWN, response))
        return None
    if response.status_code != 200:
        st.error(f"Could not load the records. "
                 f"Error {response.status_code}: {error_detail(response)}")
        return None
    return response.json()


def show_records() -> None:
    # Loaded records stay in the session, so reruns (e.g. each chat message) don't refetch them
    if "record_types" not in st.session_state:
        body = get_records("/me/records")
        if body is None:
            return
        st.session_state.record_types = body["types"]
    if not st.session_state.record_types:
        st.info("There are no records for this patient.")
        return

    resource_type = st.selectbox("Record type", st.session_state.record_types)
    loaded = st.session_state.records
    if resource_type not in loaded:
        page = get_records(f"/me/records/{resource_type}", offset=0)
        if page is None:
            return
        loaded[resource_type] = {"records": page["records"], "next_offset": page["next_offset"]}

    records = loaded[resource_type]["records"]
    next_offset = loaded[resource_type]["next_offset"]
    if not records:
        st.info(f"There are no {resource_type} records.")
        return
    st.caption(f"{len(records)} records loaded, newest first.")
    st.dataframe(
        [{"Date": r["date"] or "", "Record": r["text"], "ID": r["id"]} for r in records],
        hide_index=True,
    )

    # The backend sends 50 records per page; "More" appends the next one
    if next_offset is not None and st.button("More"):
        page = get_records(f"/me/records/{resource_type}", offset=next_offset)
        if page is not None:
            records.extend(page["records"])
            loaded[resource_type]["next_offset"] = page["next_offset"]
            st.rerun()


if "token" not in st.session_state:
    show_login()
    st.stop()

with st.sidebar:
    admin = " (admin)" if st.session_state.role == "admin" else ""
    st.write(f"Signed in as **{st.session_state.label}**{admin}")
    st.caption(f"Patient ID: {st.session_state.patient_id}")
    if st.button("Log out"):
        end_session()

chat_tab, records_tab = st.tabs(["Chat", "Records"])
with chat_tab:
    show_chat()
with records_tab:
    show_records()
