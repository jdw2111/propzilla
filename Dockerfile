FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    XDG_CACHE_HOME=/tmp

# Install GDAL/ogr2ogr (GeoPackage/FGDB/Shapefile ingestion), curl, git, build deps for tippecanoe
RUN apt-get update -qq && \
    apt-get install -y --no-install-recommends \
      gdal-bin \
      libgdal-dev \
      ca-certificates \
      curl \
      git \
      build-essential \
      libsqlite3-dev \
      zlib1g-dev \
      postgresql-client \
      age \
    && git clone --depth 1 https://github.com/felt/tippecanoe.git /tmp/tippecanoe \
    && make -C /tmp/tippecanoe -j"$(nproc)" \
    && make -C /tmp/tippecanoe install \
    && rm -rf /tmp/tippecanoe \
    && apt-get purge -y build-essential git \
    && apt-get autoremove -y \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml ./
COPY pzil ./pzil
COPY db ./db
COPY seeds ./seeds

RUN chmod -R a+rX /app/seeds && pip install --no-cache-dir .

USER nobody

ENTRYPOINT ["pzil"]
CMD ["web"]
