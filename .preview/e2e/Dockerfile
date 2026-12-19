# Preview only: the e2e smoke suite (smoke.py, standard library only), run by claude-queue after the seed with
# `compose run --rm --no-deps e2e`. It reaches the preview at its published PREVIEW_URL_* addresses.
FROM python:3.12-slim
WORKDIR /e2e
COPY smoke.py .
ENV PYTHONUNBUFFERED=1
USER 65534:65534
CMD ["python", "-I", "smoke.py"]
