FROM python:3.12-slim

WORKDIR /app

COPY pyproject.toml README.md /app/
COPY src /app/src

RUN pip install --no-cache-dir .

ENV DRAWERRR_NO_NETWORK=1

CMD ["python", "-m", "drawerrr_eval", "info"]