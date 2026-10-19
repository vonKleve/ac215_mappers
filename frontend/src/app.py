import os

import requests
import streamlit as st

st.set_page_config(page_title="Medical Assistant Agent", layout="centered")

st.title("Medical Assistant Project (MAP)")
st.write("Ask questions about a synthetic patient's medical record. Answers cite the records they use.")

# FastAPI service in Docker Compose (override with API_BASE_URL, e.g. http://localhost:8000/api/v1)
API_BASE = os.getenv("API_BASE_URL", "http://app:8000/api/v1")


@st.cache_data(ttl=60)
def load_patients() -> list[dict]:
    """The patients in the dataset the backend serves (RAG_DATASET_ID), with readable labels."""
    response = requests.get(f"{API_BASE}/agent/patients", timeout=10)
    response.raise_for_status()
    return response.json()


try:
    patients = load_patients()
except Exception as error:
    st.error(f"Could not load the patient list from the backend: {error}")
    st.stop()
if not patients:
    st.error("No patients in the served dataset (RAG_DATASET_ID). Load it first, see DEMO.md.")
    st.stop()

# The chat is about one patient at a time; switching patients starts a new chat
with st.sidebar:
    patient = st.selectbox("Patient", patients, format_func=lambda p: p["label"])
    st.caption(f"Patient ID: {patient['patient_id']}")
if st.session_state.get("patient_id") != patient["patient_id"]:
    st.session_state.patient_id = patient["patient_id"]
    st.session_state.messages = []

# Display prior chat messages when the app reruns
for message in st.session_state.messages:
    with st.chat_message(message["role"]):
        st.markdown(message["content"])

# Capture user input from the chat box
if prompt := st.chat_input("Ask about this patient's records..."):
    # Append and display user message
    st.session_state.messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)

    # Send prompt to FastAPI backend
    with st.chat_message("assistant"):
        with st.spinner("Searching the record..."):
            try:
                response = requests.post(
                    f"{API_BASE}/agent/ask",
                    json={"patient_id": st.session_state.patient_id,
                          "messages": st.session_state.messages},
                    timeout=120,
                )
                if response.status_code == 200:
                    answer = response.json().get("response", "No response returned.")
                else:
                    detail = response.json().get("detail", "") if response.headers.get(
                        "content-type", "").startswith("application/json") else ""
                    answer = f"Error {response.status_code}: {detail}"
            except Exception as e:
                answer = f"Failed to connect to backend: {str(e)}"

            st.markdown(answer)

    # Append assistant response to chat history
    st.session_state.messages.append({"role": "assistant", "content": answer})
