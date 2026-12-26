FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY checker.py coordinator.py helper.py corpus.py dashboard.html ./

EXPOSE 8000

CMD ["python", "-u", "coordinator.py"]
