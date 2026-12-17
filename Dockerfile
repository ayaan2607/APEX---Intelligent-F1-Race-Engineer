# One image for the API, the dashboard, the migrations and the command line.
# Library versions are those of requirements-lock.txt, also used by the tests.
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 TZ=UTC
WORKDIR /app

# The libraries come first: they change rarely, so their layer is reused.
COPY pyproject.toml requirements-lock.txt README.md ./
RUN mkdir -p src/apex && touch src/apex/__init__.py \
    && pip install --constraint requirements-lock.txt . \
    && pip uninstall --yes apex && rm -rf src build

COPY src ./src
COPY config ./config
RUN pip install --no-deps . && rm -rf src build \
    && useradd --create-home --uid 1000 apex && mkdir /data && chown apex /data

# The commit the image was built from, stored with every run.
ARG APEX_CODE_VERSION=""
ENV APEX_CODE_VERSION=$APEX_CODE_VERSION APEX_DATA_DIR=/data
USER apex
CMD ["apex", "--help"]
