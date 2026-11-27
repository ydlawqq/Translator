# Transtalor backend + worker image (same image, different commands).
# TeX Live is included for LaTeX-source translation mode (pdflatex/latexmk).
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

# LaTeX toolchain (no shell-escape is enforced at compile time), fonts incl. Cyrillic.
# Pango libs are required by WeasyPrint (PDF-mode output).
RUN apt-get update && apt-get install -y --no-install-recommends \
        texlive-latex-base \
        texlive-latex-recommended \
        texlive-latex-extra \
        texlive-plain-generic \
        texlive-publishers \
        texlive-bibtex-extra \
        texlive-pictures \
        texlive-fonts-recommended \
        texlive-lang-cyrillic \
        texlive-science \
        latexmk \
        cm-super \
        libpango-1.0-0 \
        libpangocairo-1.0-0 \
        libpangoft2-1.0-0 \
        curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

RUN mkdir -p /data/storage
ENV STORAGE_PATH=/data/storage

EXPOSE 8000

# API process; worker uses: python -m app.worker.run
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
