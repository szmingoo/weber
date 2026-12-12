FROM python:3.12-slim AS distribution
ADD --checksum=sha256:3b46fdcd17b82f7870bcfb874f0480a8cac79e6b89f2fd731ff4505e32e0a56a https://github.com/TESTARtool/TESTAR_dev/releases/download/v2.8.20/testar_v2.8.20_java11.zip /tmp/testar.zip
RUN python -m zipfile -e /tmp/testar.zip /tmp/testar && \
    launcher="$(find /tmp/testar -type f -path '*/bin/testar' -print -quit)" && \
    test -n "$launcher" && mv "$(dirname "$(dirname "$launcher")")" /opt/testar

FROM python:3.12-slim AS environment
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    rm -f /etc/apt/apt.conf.d/docker-clean && \
    sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources && \
    apt-get -o Acquire::Retries=3 update && apt-get -o Acquire::Retries=3 install -y --no-install-recommends \
    chromium chromium-driver default-jdk-headless fonts-liberation xauth xvfb \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 testar
# TESTAR's UI driver needs the desktop AWT libraries even with a virtual display.
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    apt-get -o Acquire::Retries=3 update && apt-get -o Acquire::Retries=3 install -y --no-install-recommends default-jre libxkbcommon-x11-0 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=distribution --chown=testar:testar /opt/testar /opt/testar
COPY --chmod=755 launch-chromium.sh /opt/weber/chromium.exe
RUN sed -i 's/\r$//' /opt/weber/chromium.exe && \
    version="$(chromedriver --version | cut -d' ' -f2)" && \
    cache="/opt/weber/drivers/chromedriver/linux-$(dpkg --print-architecture)/$version" && \
    mkdir -p "$cache" && ln -s /usr/bin/chromedriver "$cache/chromedriver"
ENV HOME=/home/testar
ENV JAVA_HOME=/usr/lib/jvm/default-java
ENV JAVA_TOOL_OPTIONS="-Dwebdriver.chrome.driver=/usr/bin/chromedriver -Dwdm.cachePath=/opt/weber/drivers -Dwdm.avoidExternalConnections=true -Dwdm.avoidExport=true"
USER testar
WORKDIR /opt/testar/bin

FROM environment
USER root
COPY --chown=testar:testar Protocol_weber_login.java /opt/testar/bin/settings/weber_login/Protocol_weber_login.java
RUN sed 's|webdriver_generic/Protocol_webdriver_generic|weber_login/Protocol_weber_login|' \
      settings/webdriver_generic/test.settings > settings/weber_login/test.settings && \
    touch settings/weber_login.sse && chown -R testar:testar settings/weber_login settings/weber_login.sse
USER testar
RUN javac -encoding UTF-8 -cp '/opt/testar/lib/*:/opt/testar/bin/settings' -d settings \
    settings/weber_login/Protocol_weber_login.java
COPY server.py /opt/weber/server.py
CMD ["python", "-u", "/opt/weber/server.py"]
