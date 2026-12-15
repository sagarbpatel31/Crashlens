FROM python:3.13-slim
COPY worker.py /worker.py
USER 65534
ENTRYPOINT ["python", "-u", "/worker.py"]
