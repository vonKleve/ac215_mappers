import os
from datetime import date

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
                "messages", "record_types", "records", "new_patient_id")

RECORD_SERVER_DOWN = "The record server is not available right now. Try again in a minute."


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


@st.cache_data(ttl=60)
def load_patients() -> list[dict]:
    """Every patient on the record server, with readable labels, for the admin's dropdown."""
    response = requests.get(f"{API_BASE}/auth/patients", timeout=10)
    response.raise_for_status()
    return response.json()


def log_in(role: str, patient_id: str) -> None:
    """Ask the backend for a session token and keep it, with who is signed in."""
    try:
        response = requests.post(f"{API_BASE}/auth/login",
                                 json={"role": role, "patient_id": patient_id}, timeout=10)
    except requests.RequestException as error:
        st.error(f"Could not reach the backend: {error}")
        return
    if response.status_code == 404:
        st.error("No patient with this ID.")
        return
    if response.status_code == 503:
        st.error(RECORD_SERVER_DOWN)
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


GENDERS = ["female", "male", "other", "unknown"]   # FHIR's values, which the backend accepts
FIELD_NAMES = {"given": "Given name", "family": "Family name", "birth_date": "Birth date", "gender": "Gender"}


def invalid_fields(response: requests.Response) -> str:
    """FastAPI's 422 body as one readable line, e.g. "Given name: String should have at least 1 character"."""
    try:
        errors = response.json().get("detail", [])
    except ValueError:
        return ""
    if not isinstance(errors, list):
        return str(errors)
    return "; ".join(f"{FIELD_NAMES.get(str(e.get('loc', [''])[-1]), e.get('loc', [''])[-1])}: {e.get('msg', '')}"
                     for e in errors)


def show_sign_up() -> None:
    """Create a patient with an empty record, show its new ID once, then log in as it."""
    st.caption("Creates a new patient with an empty record. Use made-up details only.")
    with st.form("sign_up"):
        given = st.text_input("Given name", max_chars=100)
        family = st.text_input("Family name", max_chars=100)
        birth_date = st.date_input("Birth date", value=None, min_value=date(1900, 1, 1), max_value=date.today())
        gender = st.selectbox("Gender", GENDERS)
        submitted = st.form_submit_button("Create patient", type="primary")
    if not submitted:
        return
    if not given.strip() or not family.strip() or birth_date is None:
        st.error("Enter a given name, a family name and a birth date.")
        return
    try:
        response = requests.post(f"{API_BASE}/patients", timeout=20, json={
            "given": given, "family": family, "birth_date": birth_date.isoformat(), "gender": gender})
    except requests.RequestException as error:
        st.error(f"Could not reach the backend: {error}")
        return
    if response.status_code == 422:
        st.error(f"Check the details: {invalid_fields(response)}")
        return
    if response.status_code == 503:
        st.error(RECORD_SERVER_DOWN)
        return
    if response.status_code != 201:
        st.error(f"Could not create the patient. Error {response.status_code}: {error_detail(response)}")
        return
    load_patients.clear()   # the admin's list should show the new patient now, not in a minute
    # Shown once, on the first screen after login
    st.session_state.new_patient_id = response.json()["patient_id"]
    log_in("patient", st.session_state.new_patient_id)


def show_login() -> None:
    # Why the user is back here, e.g. an expired session; kept until the next login
    if notice := st.session_state.get("notice"):
        st.warning(notice)

    role = st.radio("Log in as", ["Patient", "Admin", "Create a patient"], horizontal=True)
    if role == "Create a patient":
        show_sign_up()
        return
    if role == "Patient":
        patient_id = st.text_input("Patient ID").strip()
    else:
        # An admin can open any patient's record, so they pick from the full list
        try:
            patients = load_patients()
        except requests.HTTPError as error:
            st.error(RECORD_SERVER_DOWN if error.response.status_code == 503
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
        response = call_api("GET", path, params=params, timeout=10)
    except requests.RequestException as error:
        st.error(f"Could not reach the backend: {error}")
        return None
    if response.status_code == 503:
        st.error(RECORD_SERVER_DOWN)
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

# Right after sign-up: the new ID, once. The patient needs it to log in again.
if st.session_state.pop("new_patient_id", None) == st.session_state.patient_id:
    st.success("Your patient was created. Save this ID: you need it to log in again.")
    st.code(st.session_state.patient_id, language=None)

chat_tab, records_tab = st.tabs(["Chat", "Records"])
with chat_tab:
    show_chat()
with records_tab:
    show_records()
