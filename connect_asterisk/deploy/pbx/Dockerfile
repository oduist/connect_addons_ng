# Build from connect_asterisk/deploy with -f pbx/Dockerfile
FROM python:3.12-slim-bookworm AS base
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl tini libedit2 libjansson4 libxml2 libsqlite3-0 \
    libssl3 libuuid1 libcurl4 libncurses6 libsrtp2-1 libspeexdsp1 \
    libogg0 libvorbisfile3 libopus0 libunbound8 liburiparser1 libcap2 \
    && rm -rf /var/lib/apt/lists/*

FROM base AS build
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential pkg-config patch bzip2 wget libedit-dev libjansson-dev \
    libxml2-dev libsqlite3-dev libssl-dev uuid-dev libcurl4-openssl-dev \
    libncurses-dev libsrtp2-dev libspeexdsp-dev libogg-dev libvorbis-dev \
    libopus-dev libunbound-dev liburiparser-dev libcap-dev
WORKDIR /build
RUN curl -fsSL --retry 4 https://downloads.asterisk.org/pub/telephony/asterisk/asterisk-24.0.0.tar.gz -o asterisk.tar.gz \
    && echo 'ece42a75bc965180007c56b03f2fd1dc8484eb84fc4cddc090db0ee5d5da1af9  asterisk.tar.gz' | sha256sum -c - \
    && tar -xzf asterisk.tar.gz --strip-components=1
RUN ./configure --prefix=/usr --sysconfdir=/etc --localstatedir=/var --libdir=/usr/lib \
    --with-pjproject-bundled --with-jansson --with-ssl --with-srtp \
    && make menuselect.makeopts \
    && menuselect/menuselect --disable BUILD_NATIVE --disable-category MENUSELECT_CORE_SOUNDS \
        --disable-category MENUSELECT_MOH --disable-category MENUSELECT_EXTRA_SOUNDS \
        --disable chan_iax2 --disable res_hep --disable res_hep_pjsip --disable res_hep_rtcp \
        menuselect.makeopts
RUN make -j4 && make install DESTDIR=/stage \
    && test -f /stage/usr/lib/asterisk/modules/res_srtp.so \
    && test -f /stage/usr/lib/asterisk/modules/chan_pjsip.so

FROM base
LABEL org.opencontainers.image.title="Oduist PBX" \
      org.opencontainers.image.description="Asterisk 24 LTS managed by Oduist Connect"
COPY --from=build /stage/usr/ /usr/
COPY --from=build /stage/var/lib/ /var/lib/
COPY --from=build /build/LICENSE /usr/share/doc/asterisk/LICENSE
RUN curl -fsSL --retry 4 https://downloads.asterisk.org/pub/telephony/sounds/releases/asterisk-core-sounds-en-ulaw-1.6.1.tar.gz -o /tmp/core.tar.gz \
    && echo '83ec602fb1f2cb06a5194a95f855b84bae35d49d5bdb6fbd9274d5d1a5d16b0e  /tmp/core.tar.gz' | sha256sum -c - \
    && mkdir -p /var/lib/asterisk/sounds/en \
    && tar -xzf /tmp/core.tar.gz -C /var/lib/asterisk/sounds/en \
    && rm /tmp/core.tar.gz
COPY agent/pyproject.toml /app/
COPY agent/src/ /app/src/
RUN pip install --no-cache-dir --only-binary=av '/app[managed]' \
    && useradd --system --home /var/lib/asterisk pbx \
    && mkdir -p /var/cache/asterisk /var/lib/connect-asterisk /var/run/asterisk /var/log/asterisk /var/spool/asterisk/monitor \
    && chown -R pbx:pbx /var/cache/asterisk /var/lib/connect-asterisk /var/run/asterisk /var/log/asterisk /var/lib/asterisk /var/spool/asterisk
# Static defaults contain no credentials. Runtime secrets live in the
# separate protected include generated at startup.
COPY pbx/etc/ /etc/asterisk/
RUN chmod 0755 /etc/asterisk && chmod 0644 /etc/asterisk/*.conf
ENV PYTHONUNBUFFERED=1 HTTP_BIND_HOST=0.0.0.0 MANAGED_PBX=true RECONCILE_INTERVAL=15
USER pbx
VOLUME ["/var/lib/connect-asterisk", "/var/spool/asterisk"]
EXPOSE 5060/udp 5060/tcp 5061/tcp 8082 8088 8089
HEALTHCHECK --interval=20s --timeout=6s --start-period=25s CMD python -m connect_asterisk_agent.healthcheck /asterisk/healthz || exit 1
ENTRYPOINT ["/usr/bin/tini","--"]
CMD ["python", "-m", "connect_asterisk_agent.pbx"]
