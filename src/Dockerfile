FROM python:3.11-slim-bookworm@sha256:239247b4474bd06f64928957080b8b3f0e6b889288c1d1c9cbe77ad489628254

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && groupadd --gid 10001 app \
    && useradd --uid 10001 --gid app --create-home app \
    && install -d -o app -g app /app/assets/files /app/assets/database /app/assets/flower
# Wheel is only a build utility; the base image's copy requires a newer
# packaging than the established LangChain version supports at runtime.
RUN python -m pip uninstall -y wheel && python -m pip check
COPY --chown=app:app . ./
USER 10001:10001
EXPOSE 5000 5555
ENTRYPOINT ["python", "-m", "scripts.container_runtime"]
CMD ["api"]
