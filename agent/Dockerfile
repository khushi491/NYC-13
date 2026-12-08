FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY main_street_advisor ./main_street_advisor
COPY static ./static
COPY server.py ./server.py

ENV PORT=8080
ENV GOOGLE_GENAI_USE_VERTEXAI=TRUE
ENV GOOGLE_CLOUD_LOCATION=global
ENV BQ_DATASET=a4i_econ
ENV MODEL_NAME=gemini-3.6-flash
ENV ENABLE_BIGQUERY_MCP=true

EXPOSE 8080

CMD ["sh", "-c", "uvicorn server:app --host 0.0.0.0 --port ${PORT}"]
