# Build from the repository root: docker build -f operations/self-hosted/Dockerfile -t siren-data .
FROM python:3.13-alpine@sha256:9ba6d8cbebf0fb6546ae71f2a1c14f6ffd2fdab83af7fa5669734ef30ad48844
COPY operations/ops-lens/requirements.txt /tmp/requirements.txt
RUN python -m pip install --disable-pip-version-check --no-cache-dir --only-binary=:all: -r /tmp/requirements.txt
COPY operations/self-hosted/siren_data.py clusters/re8ch/ops-lens/ops_lens.py clusters/re8ch/ops-lens/siren_plugin.py clusters/re8ch/ops-lens/siren_strands.py /app/
ENV PYTHONDONTWRITEBYTECODE=1
USER 65532
EXPOSE 8080
CMD ["python3", "/app/siren_data.py"]
