# syntax=docker/dockerfile:1
FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    PIP_BREAK_SYSTEM_PACKAGES=1

# TeX Live + Pandoc + SVG/PDF rasterization + base utilities
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    git \
    gnupg \
    python3 \
    python3-pip \
    pandoc \
    poppler-utils \
    mupdf-tools \
    ghostscript \
    librsvg2-bin \
    dvisvgm \
    lmodern \
    texlive-extra-utils \
    texlive-latex-base \
    texlive-latex-recommended \
    texlive-latex-extra \
    texlive-fonts-recommended \
    texlive-fonts-extra \
    texlive-luatex \
    texlive-pictures \
    texlive-pstricks \
    texlive-science \
    texlive-lang-japanese \
    latexmk \
  && rm -rf /var/lib/apt/lists/*

# Node.js 22 for Astro site builds, unit tests, and CI/local parity
RUN curl -fsSL https://deb.nodesource.com/setup_22.x | bash - \
  && apt-get install -y --no-install-recommends nodejs \
  && rm -rf /var/lib/apt/lists/*

# Python packages used by scratch/tex_to_md.py and scratch/generate_problem_ogp.py
RUN python3 -m pip install --no-cache-dir \
    TexSoup \
    pypandoc \
    pyyaml \
    Pillow

# Prevent git dubious-ownership errors on mounted workspaces and refresh fontconfig cache
RUN git config --system --add safe.directory '*' \
  && fc-cache -f

WORKDIR /work
