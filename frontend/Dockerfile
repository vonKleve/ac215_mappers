FROM python:3.14-slim

WORKDIR /app

RUN pip install --no-cache-dir streamlit requests

COPY frontend/src/app.py ./app.py

EXPOSE 8501

CMD ["streamlit", "run", "app.py", "--server.address=0.0.0.0", "--server.port=8501"]
