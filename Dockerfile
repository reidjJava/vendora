FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml ./
COPY requirements ./requirements
COPY shopbot ./shopbot
ARG BOT_EXTRA=all
RUN pip install --no-cache-dir -c requirements/runtime.txt ".[${BOT_EXTRA}]" && useradd -m -u 10001 shopbot && mkdir /app/data && chown shopbot /app/data
USER shopbot
CMD ["python", "-m", "shopbot", "run"]
