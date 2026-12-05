FROM python:3.11-slim
WORKDIR /app
RUN pip install --no-cache-dir web3==6.19.0 PyNaCl==1.5.0 requests==2.32.3
COPY agent.py /app/agent.py
CMD ["python", "/app/agent.py"]
