FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY main.py .
COPY custom_components/captron_seh11/__init__.py custom_components/captron_seh11/connector.py custom_components/captron_seh11/effects.py custom_components/captron_seh11/modbus.py ./custom_components/captron_seh11/
CMD ["python", "-u", "main.py"]
