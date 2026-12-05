FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app/ ./relayer/app/
# Post-review remediation (signer/transport separation, see relayer/attestor/settings.py):
# the attestor package is built into the same image so it can run as a separate container from
# the same build context -- see relayer/attestor/README.md for the two entrypoints this image
# now supports (relayer vs. attestor) and why they must run as separate processes/containers,
# never combined back into one, for the separation to mean anything.
COPY attestor/ ./relayer/attestor/

EXPOSE 8000

ENV PYTHONPATH=/app

CMD ["uvicorn", "relayer.app.main:app", "--host", "0.0.0.0", "--port", "8000"]
