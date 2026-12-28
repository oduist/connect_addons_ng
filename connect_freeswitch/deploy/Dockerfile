###############################################################################
# Stage 1: Build FreeSWITCH + mod_piper_tts from source
###############################################################################
FROM debian:bookworm AS builder

ARG FS_VERSION=v1.10.12
ARG PIPER_VERSION=1.2.0
ARG MOD_PIPER_TTS_VERSION=v1.0.2

# Build dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential autoconf automake libtool libtool-bin pkg-config cmake \
    git ca-certificates curl wget python3 yasm \
    # FreeSWITCH core
    libssl-dev libcurl4-openssl-dev libpcre3-dev libsqlite3-dev \
    libedit-dev zlib1g-dev uuid-dev libspeex-dev libspeexdsp-dev \
    # Module deps
    libopus-dev libsndfile1-dev libtiff-dev libjpeg-dev \
    libwebsockets-dev libboost-system-dev libboost-thread-dev \
    && rm -rf /var/lib/apt/lists/*

# ── Build libks2 (needed for mod_verto, mod_rtc) ────────────────────────────
RUN git clone --depth 2 --branch v2.0.10 https://github.com/signalwire/libks.git /usr/src/libks \
    && cd /usr/src/libks \
    && GIT_COMMITTER_NAME=build GIT_COMMITTER_EMAIL=build@build git tag -a v2.0.10 -m "v2.0.10" --force \
    && cmake -DCMAKE_INSTALL_PREFIX=/usr -DCMAKE_BUILD_TYPE=Release . \
    && make -j$(nproc) && make install

# ── Build sofia-sip (removed from FS tree since v1.10.4) ────────────────────
RUN git clone --depth 1 https://github.com/freeswitch/sofia-sip.git /usr/src/sofia-sip \
    && cd /usr/src/sofia-sip \
    && ./bootstrap.sh \
    && ./configure --prefix=/usr \
    && make -j$(nproc) && make install

# ── Build spandsp (removed from FS tree since v1.10.4) ──────────────────────
RUN git clone --depth 1 https://github.com/freeswitch/spandsp.git /usr/src/spandsp \
    && cd /usr/src/spandsp \
    && ./bootstrap.sh \
    && ./configure --prefix=/usr \
    && make -j$(nproc) && make install

RUN ldconfig

# ── Clone FreeSWITCH ────────────────────────────────────────────────────────
RUN git clone --depth 1 --branch ${FS_VERSION} \
    https://github.com/signalwire/freeswitch.git /usr/src/freeswitch

# mod_xml_rpc has no listen-address setting and otherwise binds its management
# API to every host interface. Keep the plain-HTTP backend loopback-only; the
# public route is the managed Traefik HTTPS edge (ADR-044).
COPY patches/mod_xml_rpc-loopback.patch /tmp/mod_xml_rpc-loopback.patch
RUN git -C /usr/src/freeswitch apply --check /tmp/mod_xml_rpc-loopback.patch \
    && git -C /usr/src/freeswitch apply /tmp/mod_xml_rpc-loopback.patch

# ── Add mod_piper_tts to the source tree ────────────────────────────────────
COPY patches/mod_piper_tts-language-cache.patch /tmp/mod_piper_tts-language-cache.patch
RUN git clone --depth 1 --branch ${MOD_PIPER_TTS_VERSION} \
    https://github.com/aks-devs/mod_piper_tts.git /tmp/mod_piper_tts \
    && git -C /tmp/mod_piper_tts apply --check /tmp/mod_piper_tts-language-cache.patch \
    && git -C /tmp/mod_piper_tts apply /tmp/mod_piper_tts-language-cache.patch \
    && cp -r /tmp/mod_piper_tts/sources \
       /usr/src/freeswitch/src/mod/asr_tts/mod_piper_tts

# mod_audio_fork is vendored so image builds do not depend on a mutable or
# disappearing third-party repository.
COPY mod_audio_fork /usr/src/freeswitch/src/mod/applications/mod_audio_fork
# Call lifecycle fixes: crashes, a deadlock and leaked connections when calls end
# or the websocket peer misbehaves. The patch also adds test/smoke/lifecycle.sh.
COPY patches/mod_audio_fork-session-lifecycle.patch /tmp/mod_audio_fork-session-lifecycle.patch
RUN cd /usr/src/freeswitch/src/mod/applications/mod_audio_fork \
    && patch -p1 --fuzz=0 < /tmp/mod_audio_fork-session-lifecycle.patch

# ── Bootstrap FreeSWITCH (cached independently of module list) ─────────────
WORKDIR /usr/src/freeswitch

RUN ./bootstrap.sh -j

# ── Module list (changing this invalidates configure + make, but not bootstrap)
RUN cat > modules.conf <<'MODULES'
loggers/mod_logfile
xml_int/mod_xml_curl
xml_int/mod_xml_cdr
xml_int/mod_xml_rpc
event_handlers/mod_event_socket
endpoints/mod_sofia
endpoints/mod_loopback
endpoints/mod_rtc
endpoints/mod_verto
applications/mod_commands
applications/mod_curl
applications/mod_dptools
applications/mod_http_cache
applications/mod_fifo
applications/mod_valet_parking
applications/mod_audio_fork
formats/mod_local_stream
dialplans/mod_dialplan_xml
codecs/mod_opus
formats/mod_sndfile
formats/mod_native_file
formats/mod_tone_stream
asr_tts/mod_piper_tts
MODULES

RUN ./configure \
    --prefix=/usr/local/freeswitch \
    --enable-core-pgsql-support=no \
    --without-python \
    --without-erlang \
    --without-java

# The vendored mod_audio_fork sources predate FreeSWITCH's strict in-tree
# module CFLAGS (-Werror -pedantic -Wdeclaration-after-statement), and the
# in-tree build ignores per-module Makefile.am CFLAGS. Neutralize bare -Werror
# across the build files so the vendored code compiles verbatim; the warnings
# remain visible but non-fatal. -Werror=<name> forms are left untouched.
RUN find . \( -name Makefile -o -name '*.mk' -o -name 'modmake.rules' -o -name 'modmake.rulesam' \) -print0 \
    | xargs -0 -r sed -i -E 's/-Werror($|[[:space:]])/-Wno-error\1/g'

RUN make -j$(nproc)
RUN make install

# ── Collect all shared library dependencies automatically ────────────────────
# Scan all FS binaries/modules with ldd, extract resolved lib paths (the path
# after "=>"), and copy them into a staging dir for the runtime image.
RUN mkdir -p /staging/usr/lib \
    && find /usr/local/freeswitch/bin /usr/local/freeswitch/lib -type f \( -executable -o -name '*.so*' \) \
       -exec ldd {} + 2>/dev/null \
       | awk '/=>/ && /\// { for(i=1;i<=NF;i++) if($i ~ /^\//) print $i }' \
       | sort -u \
       | while read lib; do \
           case "$(basename "$lib")" in \
               libc.so*|libm.so*|libpthread*|libdl*|librt.so*|ld-linux*) continue ;; \
           esac; \
           cp -vL "$(readlink -f "$lib")" "/staging/usr/lib/$(basename "$lib")" || true; \
       done \
    && ldconfig -N /staging/usr/lib

# ── Download piper binary ───────────────────────────────────────────────────
RUN curl -fSL --http1.1 --retry 5 --retry-all-errors --retry-delay 2 \
    https://github.com/rhasspy/piper/releases/download/v${PIPER_VERSION}/piper_amd64.tar.gz \
    -o /tmp/piper.tar.gz \
    && mkdir -p /opt/piper \
    && tar -xzf /tmp/piper.tar.gz -C /opt/piper --strip-components=1 \
    && rm /tmp/piper.tar.gz

# ── Download voice models ───────────────────────────────────────────────────
# Each entry: <short>:<full>:<voice>:<quality>[:<dest-suffix>]
# Resolves to https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/<short>/<full>/<voice>/<quality>/<full>-<voice>-<quality>.onnx[.json]
# Optional <dest-suffix> overrides the local filename slug (e.g. ASCII-only)
# when the upstream voice name contains non-ASCII characters.
# Keep this list in sync with piper_tts.conf.xml and the language Selection
# in connect.callflow._get_language_selection().
RUN mkdir -p /opt/piper/models \
    && set -eu \
    && models="\
ca:ca_ES:upc_ona:medium \
cs:cs_CZ:jirka:medium \
da:da_DK:talesyntese:medium \
de:de_DE:thorsten:medium \
en:en_GB:alba:medium \
en:en_US:lessac:medium \
es:es_ES:davefx:medium \
es:es_MX:claude:high \
fi:fi_FI:harri:medium \
fr:fr_FR:siwis:medium \
hu:hu_HU:anna:medium \
is:is_IS:salka:medium \
it:it_IT:paola:medium \
nl:nl_BE:nathalie:medium \
nl:nl_NL:mls:medium \
pl:pl_PL:gosia:medium \
pt:pt_BR:faber:medium \
pt:pt_PT:tug%C3%A3o:medium:tugao \
ro:ro_RO:mihai:medium \
ru:ru_RU:irina:medium \
sk:sk_SK:lili:medium \
sv:sv_SE:nst:medium \
tr:tr_TR:dfki:medium \
uk:uk_UA:ukrainian_tts:medium \
vi:vi_VN:vais1000:medium \
zh:zh_CN:huayan:medium" \
    && base="https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0" \
    && for spec in $models; do \
         short=$(echo "$spec" | cut -d: -f1); \
         full=$(echo "$spec"  | cut -d: -f2); \
         voice=$(echo "$spec" | cut -d: -f3); \
         quality=$(echo "$spec" | cut -d: -f4); \
         alias=$(echo "$spec" | cut -d: -f5); \
         dest_voice=${alias:-$voice}; \
         dest="/opt/piper/models/${full}-${dest_voice}-${quality}"; \
         url="${base}/${short}/${full}/${voice}/${quality}/${full}-${voice}-${quality}"; \
         echo "==> ${full}-${dest_voice}-${quality}"; \
         curl -fSL --http1.1 --retry 5 --retry-all-errors --retry-delay 2 "${url}.onnx"      -o "${dest}.onnx"; \
         curl -fSL --http1.1 --retry 5 --retry-all-errors --retry-delay 2 "${url}.onnx.json" -o "${dest}.onnx.json"; \
       done

###############################################################################
# Stage 2: Minimal runtime image
###############################################################################
FROM debian:bookworm-slim

# Minimal runtime packages (libc, libgcc, etc. already in base image)
# python3 is needed for ACME cert extraction at startup
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates wget python3 openssl \
    && rm -rf /var/lib/apt/lists/*

# FreeSWITCH installation
COPY --from=builder /usr/local/freeswitch /usr/local/freeswitch

# All shared library dependencies (auto-collected via ldd in builder stage)
COPY --from=builder /staging/usr/lib/ /usr/lib/

# Piper TTS binary + voice models
COPY --from=builder /opt/piper /opt/piper

RUN ldconfig

# Required runtime directories. The entrypoint downloads sound tarballs into
# /usr/share/freeswitch/sounds (mounted as a volume), but mod_local_stream
# resolves $${sounds_dir} which points inside the FreeSWITCH prefix, so we
# expose the same path under both locations via a symlink.
RUN mkdir -p /usr/local/freeswitch/var/run/freeswitch \
             /usr/local/freeswitch/var/log/freeswitch \
             /usr/share/freeswitch/sounds \
    && rm -rf /usr/local/freeswitch/share/freeswitch/sounds \
    && ln -s /usr/share/freeswitch/sounds /usr/local/freeswitch/share/freeswitch/sounds

# Convenience symlinks
RUN ln -sf /usr/local/freeswitch/bin/freeswitch /usr/bin/freeswitch \
    && ln -sf /usr/local/freeswitch/bin/fs_cli /usr/bin/fs_cli

# Replace vanilla config with our custom config
RUN rm -rf /usr/local/freeswitch/etc/freeswitch/*
COPY freeswitch/conf/ /usr/local/freeswitch/etc/freeswitch/

# Copy entrypoint
COPY docker-entrypoint.sh /docker-entrypoint.sh
RUN chmod +x /docker-entrypoint.sh

ENV ODOO_URL=http://localhost:8069 \
    SOUND_RATES=8000:16000:32000:48000 \
    SOUND_TYPES=music:en-us-callie \
    EPMD=false \
    DUMPCAP=false \
    FS_DOMAIN=localhost \
    FS_LOG_LEVEL=info \
    FS_SOFIA_LOG_LEVEL=0

VOLUME ["/usr/share/freeswitch/sounds"]

HEALTHCHECK --interval=15s --timeout=5s --start-period=120s --retries=3 \
    CMD fs_cli -p "${FS_ESL_PASSWORD:-ConnectNGESLPassword}" -x "status" | grep -q '^UP' || exit 1

ENTRYPOINT ["/docker-entrypoint.sh"]
