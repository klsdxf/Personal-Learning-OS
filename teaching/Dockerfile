FROM node:22-alpine AS frontend
WORKDIR /web
COPY web/package*.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

FROM python:3.12-slim AS teaching_base
WORKDIR /app
COPY teaching/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY teaching/ /app/teaching/
COPY --from=frontend /web/dist /app/web/dist
USER 65534:65534
CMD ["uvicorn","teaching.api:app","--host","0.0.0.0","--port","8000","--no-access-log"]

FROM teaching_base AS combined
USER root
COPY companion/requirements.txt /app/companion-requirements.txt
RUN pip install --no-cache-dir -r /app/companion-requirements.txt && install -d -o 65534 -g 65534 /var/lib/learning-companion
COPY companion/ /app/companion/
COPY learning_os/ /app/learning_os/
USER 65534:65534
CMD ["uvicorn","learning_os.app:app","--host","0.0.0.0","--port","8000","--no-access-log"]

FROM teaching_base AS standalone

