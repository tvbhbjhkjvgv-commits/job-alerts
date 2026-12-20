FROM node:24-bookworm-slim AS ui
WORKDIR /app/ui
COPY ui/package*.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund
COPY ui/ ./
COPY docs/data.js docs/parse.js /app/docs/
RUN npm run build

FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements*.txt ./
RUN pip install --no-cache-dir -r requirements-platform.txt && useradd --create-home alerts
COPY manage.py brain.py job_match_runner.py company_portals.py ./
COPY alerts/ ./alerts/
COPY --from=ui /app/assets/ ./assets/
RUN ALERTS_DEV=1 python manage.py collectstatic --noinput
USER alerts
EXPOSE 8000
CMD ["gunicorn","alerts.wsgi:application","--bind","0.0.0.0:8000","--workers","2","--threads","4","--timeout","60"]
