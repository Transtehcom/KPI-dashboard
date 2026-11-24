FROM python:3.14-slim
WORKDIR /srv/dashboard
RUN pip install --no-cache-dir openpyxl==3.1.5
COPY app/ app/
COPY web/ web/
COPY kpi_rules.json preview_server.py ./
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PREVIEW_HOST=0.0.0.0 PREVIEW_PORT=8080
CMD ["python", "preview_server.py"]
