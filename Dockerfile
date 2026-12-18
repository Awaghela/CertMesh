FROM python:3.13-slim AS build
WORKDIR /src
RUN python -m venv /opt/venv
COPY requirements.txt .
RUN /opt/venv/bin/pip install --no-cache-dir -r requirements.txt
COPY pyproject.toml ./
COPY certmesh ./certmesh
RUN /opt/venv/bin/pip install --no-cache-dir --no-deps .

FROM python:3.13-slim
ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN useradd --system --uid 10001 --no-create-home certmesh
COPY --from=build /opt/venv /opt/venv
# The benchmark ships too, so it can run as a one-off task: `benchmark` as the command.
WORKDIR /app
COPY bench ./bench
USER 10001
EXPOSE 8000 9000
# One image, three roles: api, worker, edge.
ENTRYPOINT ["python", "-m", "certmesh"]
CMD ["api", "--host", "0.0.0.0"]
