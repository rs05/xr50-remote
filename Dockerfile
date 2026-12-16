FROM python:3.12-slim

WORKDIR /app
COPY app.py bravia.py wake.py ./
COPY static ./static

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER nobody
EXPOSE 8080
CMD ["python", "app.py"]
