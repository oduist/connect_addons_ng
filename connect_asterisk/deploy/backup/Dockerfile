FROM postgres:18-trixie AS tools
RUN apt-get update && apt-get install -y --no-install-recommends \
        age ca-certificates python3 python3-boto3 python3-psycopg2 \
    && rm -rf /var/lib/apt/lists/*
ENV AWS_EC2_METADATA_DISABLED=true PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY snapshot.py /app/
ENTRYPOINT ["python3", "/app/snapshot.py"]
CMD ["--help"]
