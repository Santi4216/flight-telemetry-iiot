FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY *.py ./
RUN useradd --system app
USER app

# ENTRYPOINT, not CMD, so `docker compose run simulator --speed 60` passes flags.
ENTRYPOINT ["python", "flight_simulator.py"]
