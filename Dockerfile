FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt
COPY contracts.py .
COPY data/*.py data/
COPY expr/*.py expr/
COPY translator/*.py translator/
CMD ["python", "-m", "uvicorn", "translator.server:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
