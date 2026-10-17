import streamlit as st
import requests

st.set_page_config(page_title="Medical Assistant Agent", layout="centered")

st.title("Medical Assistant Project (MAP)")
st.write("Chat with your clinical ReAct agent backed by PostgreSQL.")

# API URL (points to the FastAPI service in Docker Compose, or localhost)
API_URL = "http://rag-app:8000/api/v1/agent/ask"

# Initialize chat history in session state
if "messages" not in st.session_state:
    st.session_state.messages = []

# Display prior chat messages when the app reruns
for message in st.session_state.messages:
    with st.chat_message(message["role"]):
        st.markdown(message["content"])

# Capture user input from the chat box
if prompt := st.chat_input("Ask about patient records or clinical data..."):
    # Append and display user message
    st.session_state.messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)

    # Send prompt to FastAPI backend
    with st.chat_message("assistant"):
        with st.spinner("Analyzing and querying database..."):
            try:
                response = requests.post(API_URL, json={"messages": st.session_state.messages}, timeout=60)
                if response.status_code == 200:
                    answer = response.json().get("response", "No response returned.")
                else:
                    answer = f"Error: Server returned status {response.status_code}"
            except Exception as e:
                answer = f"Failed to connect to backend: {str(e)}"
            
            st.markdown(answer)
            
    # Append assistant response to chat history
    st.session_state.messages.append({"role": "assistant", "content": answer})
