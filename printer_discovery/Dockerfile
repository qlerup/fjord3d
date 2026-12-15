FROM python:3.12-slim
WORKDIR /app
RUN mkdir -p /run/fjord3d-discovery/ipc && chown 1001:1001 /run/fjord3d-discovery/ipc
COPY __init__.py __main__.py ./printer_discovery/
USER 1001:1001
CMD ["python", "-B", "-m", "printer_discovery"]
