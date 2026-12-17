FROM python:3.13-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY main.py budget.py rate_limit.py ./

CMD ["python", "-m", "uvicorn", "main:app", "--host", "0.0.0.0"]
