FROM python:3.13-slim AS base
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources

FROM base AS build
WORKDIR /build
RUN apt-get -o Acquire::Retries=3 update \
    && apt-get -o Acquire::Retries=3 install -y --no-install-recommends \
       gcc libc6-dev pkg-config default-libmysqlclient-dev
COPY requirements.txt .
RUN pip install --timeout 60 --no-cache-dir --prefix=/install -r requirements.txt

FROM base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
RUN apt-get -o Acquire::Retries=3 update && apt-get -o Acquire::Retries=3 install -y --no-install-recommends libmariadb3 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=build /install/ /usr/local/
COPY . .
RUN useradd --create-home student && mkdir -p private_media staticfiles \
    && chown student:student private_media staticfiles
USER student
EXPOSE 8000
CMD ["python", "scripts/docker_start.py"]
