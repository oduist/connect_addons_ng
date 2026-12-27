FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY copilot.py .
USER 65534:65534
EXPOSE 7861
CMD ["python", "-B", "copilot.py"]
