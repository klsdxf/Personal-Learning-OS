FROM node:22-alpine AS frontend
WORKDIR /web
COPY web/package*.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

FROM python:3.12-slim
WORKDIR /app
COPY teaching/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY teaching/ /app/teaching/
COPY --from=frontend /web/dist /app/web/dist
USER 65534:65534
CMD ["uvicorn","teaching.api:app","--host","0.0.0.0","--port","8000","--no-access-log"]

