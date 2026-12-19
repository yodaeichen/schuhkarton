FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 \
    && rm -rf /var/lib/apt/lists/* && useradd -r -u 1000 -d /data schuhkarton && install -d -o schuhkarton /data
COPY . /src
RUN pip install --no-cache-dir /src && rm -rf /src
USER schuhkarton
ENV SK_DATA=/data SK_HOST=0.0.0.0 SK_PORT=8090
VOLUME /data
EXPOSE 8090
HEALTHCHECK --interval=60s CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8090/anmelden')"
CMD ["schuhkarton", "start"]
