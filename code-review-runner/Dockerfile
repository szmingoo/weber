FROM python:3.12-slim-trixie

ARG TARGETARCH
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl git \
    && rm -rf /var/lib/apt/lists/* \
    && case "$TARGETARCH" in \
         amd64) digest=a91fea039d7070f8155e8bdaac3b8324e97104fb510ac0fa97de40e622ee3fff ;; \
         arm64) digest=14178ea02994a1857181ce8cba26cb0fd3ca7c9fbaf95cddd6e356d96314b9c3 ;; \
         *) exit 1 ;; \
       esac \
    && curl --fail --silent --show-error --location --retry 3 \
       "https://github.com/alibaba/open-code-review/releases/download/v1.14.6/opencodereview-linux-$TARGETARCH" \
       --output /usr/local/bin/ocr \
    && echo "$digest  /usr/local/bin/ocr" | sha256sum --check \
    && chmod 0755 /usr/local/bin/ocr \
    && mkdir -p /app /work \
    && chown 10001:10001 /work

WORKDIR /app
RUN chmod 0700 /work
COPY run_review.py diff_recovery.py /app/
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TMPDIR=/work HOME=/work
USER 10001:10001
ENTRYPOINT ["python", "/app/run_review.py"]
