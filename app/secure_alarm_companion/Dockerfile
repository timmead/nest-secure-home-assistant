# Secure Alarm Companion: build of the upstream OpenWeave owner service.
# Build context: the repository root (for upstream.lock).
# The build steps follow upstream's server/Dockerfile (Apache-2.0); see NOTICE.
# This file is licensed under the Apache License, Version 2.0, as a derivative of
# that Dockerfile (see NOTICE); the rest of this repository is MIT.

FROM ubuntu:22.04 AS builder
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    git build-essential autoconf automake libtool pkg-config \
    libsqlite3-dev libssl-dev python3 python3-dev python-is-python3 \
    perl libtext-template-perl curl wget ca-certificates patch \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build
COPY upstream.lock /build/upstream.lock

# 1. Upstream project at the pinned commit.
RUN . /build/upstream.lock \
    && git init -q upstream && cd upstream \
    && git remote add origin "$UPSTREAM_REPO" \
    && git fetch -q --depth 1 origin "$UPSTREAM_COMMIT" \
    && git checkout -q --detach FETCH_HEAD

# 2. OpenWeave at the pinned commit, with its dependencies.
RUN . /build/upstream.lock \
    && git clone --recursive https://github.com/openweave/openweave-core.git openweave-src \
    && cd openweave-src \
    && git checkout "$OPENWEAVE_COMMIT" \
    && git submodule update --init --recursive \
    && for pair in nlassert:$NLASSERT_COMMIT nlfaultinjection:$NLFAULTINJECTION_COMMIT \
                   nlio:$NLIO_COMMIT nlunit-test:$NLUNIT_TEST_COMMIT; do \
         dep="${pair%%:*}"; sha="${pair##*:}"; \
         mkdir -p "third_party/${dep}/repo" && git -C "third_party/${dep}/repo" init -q \
         && git -C "third_party/${dep}/repo" remote add origin "https://github.com/nestlabs/${dep}.git" \
         && git -C "third_party/${dep}/repo" fetch -q --depth 1 origin "$sha" \
         && git -C "third_party/${dep}/repo" checkout -q --detach FETCH_HEAD; \
       done

# 3. Apply upstream's patches and add its sources, then our build fix
# (docs/decisions/0002-amd64-build.md: compile MockTunnelServer.cpp into
# mock_device). Both touch Makefile.am, so bootstrap runs once, after both.
COPY app/secure_alarm_companion/patches/ /build/sac-patches/
RUN cp upstream/server/patches/GuardEnrollment.h upstream/server/patches/GuardEnrollment.cpp \
       upstream/server/patches/MockTunnelServer.cpp openweave-src/src/test-apps/ \
    && mkdir owner-service \
    && cp upstream/server/owner-service/wyse_owner_service_v2.cpp \
          upstream/server/owner-service/wyse_owner_service_v2.mk owner-service/ \
    && cd openweave-src \
    && git apply /build/upstream/server/patches/openweave-core.patch \
    && git apply /build/sac-patches/mock-device-tunnel-server.patch \
# 3b. Upstream's guard_alarm.py and detect_enroll.py call
# ConnectDirectWithAccessToken, which its openweave patch never adds (only the
# pairing-code variant). Without it the fabric secret cannot be read.
    && git apply /build/sac-patches/0003-direct-access-token-connect.patch \
    && ./bootstrap

# 3c. Per-role listen port (WYSE_LISTEN_PORT) so the three roles can share one
# container; see docs/decisions/0001-three-roles-one-container.md. Touches
# openweave-src/ and owner-service/, so it is applied from /build.
RUN cd /build && git apply /build/sac-patches/0001-listen-address.patch \
# 3d. The Guard's account binding uses unixepoch(), which this base's SQLite
# 3.37 lacks; without this every enrolment fails with Common 0x0020.
    && git apply /build/sac-patches/0002-sqlite-3.37-unixepoch.patch \
# 3e. Never delay the Guard subscription with a settings notify; push settings
# one stage at a time (sac_push_traits) and report the outcome in the live state.
    && git apply /build/sac-patches/0004-safe-settings-push.patch

# 4. Configure and build.
RUN mkdir -p /build/openweave-build && cd /build/openweave-build \
    && /build/openweave-src/configure \
        --with-target-network=sockets --with-crypto=openssl --with-openssl=/usr --with-bluez=no \
        --disable-java --disable-docs --disable-warnings-as-errors \
        'CFLAGS=-g -O2 -Wno-error' 'CXXFLAGS=-g -O2 -Wno-error' LIBS=-lsqlite3 \
    && make -j"$(nproc)" -C third_party \
    && make .local-version \
    && make -j"$(nproc)" -C src/lib/support \
    && make -C src/include \
    && make -j"$(nproc)" -C src/lib \
    && make -j"$(nproc)" -C src/tools/weave \
    && make -j"$(nproc)" -C src/device-manager/python \
    && make -j"$(nproc)" -C src/test-apps \
         libWeaveTestCommon.a libMockBlePlatformDelegate.a libMockBleApplicationDelegate.a \
         mock_device-MockTunnelServer.o mock_device-MockPairingServer.o mock_device-GuardEnrollment.o \
    && make -C src/test-apps -f Makefile -f /build/owner-service/wyse_owner_service_v2.mk \
         CHECK_DIR=/build/owner-service owner-service-v2

# s6-overlay v3, pinned by version and sha256 (released 2026-07-16).
FROM ubuntu:22.04 AS s6
ARG TARGETARCH
ARG S6_OVERLAY_VERSION=3.2.3.2
ARG S6_SHA256_NOARCH=5379750ed30a84bbd2e2dd74847ba6b5bd29cd0b2e3ea2ec58049b57eb2eda12
ARG S6_SHA256_X86_64=e6befcc96a437a3831386ecfc51808c5d3e939dc5fe3c02ae9284599e8aa2408
ARG S6_SHA256_AARCH64=b17f17a82e7a515c682a91edaf2ffdabb73f891981b6c1fd712115693a2f8b4c
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates xz-utils \
    && rm -rf /var/lib/apt/lists/*
RUN set -eu; \
    case "${TARGETARCH:?BuildKit must set TARGETARCH}" in \
      amd64) arch=x86_64; sum="$S6_SHA256_X86_64" ;; \
      arm64) arch=aarch64; sum="$S6_SHA256_AARCH64" ;; \
      *) echo "unsupported TARGETARCH $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    base="https://github.com/just-containers/s6-overlay/releases/download/v${S6_OVERLAY_VERSION}"; \
    curl -fsSL -o /tmp/noarch.tar.xz "$base/s6-overlay-noarch.tar.xz"; \
    curl -fsSL -o /tmp/arch.tar.xz "$base/s6-overlay-${arch}.tar.xz"; \
    echo "${S6_SHA256_NOARCH}  /tmp/noarch.tar.xz" | sha256sum -c -; \
    echo "${sum}  /tmp/arch.tar.xz" | sha256sum -c -; \
    mkdir /s6root; \
    tar -C /s6root -Jxpf /tmp/noarch.tar.xz; \
    tar -C /s6root -Jxpf /tmp/arch.tar.xz

FROM ubuntu:22.04
ARG BUILD_VERSION=dev
ARG BUILD_ARCH=amd64
ENV DEBIAN_FRONTEND=noninteractive
# libssl3: OpenWeave links the system libcrypto (ADR 0004).
# python3-six: openweave/WeaveDeviceMgr.py imports it.
RUN apt-get update && apt-get install -y --no-install-recommends \
    libstdc++6 libsqlite3-0 libssl3 iproute2 python3 python3-six openssl tzdata \
    && rm -rf /var/lib/apt/lists/*
COPY --from=s6 /s6root/ /
RUN groupadd --system --gid 990 sac \
    && useradd --system --uid 990 --gid sac --home-dir /nonexistent --no-create-home \
       --shell /usr/sbin/nologin sac

COPY --from=builder /build/owner-service/owner-service-v2 /usr/local/bin/owner-service-v2
COPY --from=builder /build/openweave-build/src/tools/weave/weave /usr/local/bin/weave
COPY --from=builder /build/upstream/server/owner-service/*.py /opt/sac/upstream/owner-service/
# Upstream's install layout (NSR_INSTALL_DIR default): enrollment scripts with
# the openweave package beside them. Upstream scripts put this directory on
# sys.path themselves.
COPY --from=builder /build/upstream/server/enrollment/*.py /opt/nest-guard-enrollment/
COPY --from=builder /build/openweave-src/src/device-manager/python/openweave /opt/nest-guard-enrollment/openweave
COPY --from=builder /build/openweave-build/src/device-manager/python/.libs/_WeaveDeviceMgr.so /opt/nest-guard-enrollment/openweave/_WeaveDeviceMgr.so
# openweave's WeaveTLV.py predates Python 3.10, which removed the ABC aliases
# from collections. The breakage is via WdmClient -> GenericTraitUpdatableDataSink
# -> WeaveTLV (used by guard_alarm's GetFabricConfig path and Detect pairing) and
# fails with "cannot import name 'Mapping' from 'collections'". Enrolment imports
# only WeaveDeviceMgr and is unaffected.
RUN sed -i 's/^from collections import Mapping, Sequence, OrderedDict$/from collections import OrderedDict\nfrom collections.abc import Mapping, Sequence/' \
        /opt/nest-guard-enrollment/openweave/WeaveTLV.py \
    && grep -q '^from collections.abc import Mapping, Sequence$' /opt/nest-guard-enrollment/openweave/WeaveTLV.py
# Upstream's hard-coded data root resolves into the app's /data volume.
RUN ln -s /data/nest-guard-controller /var/lib/nest-guard-controller
# Upstream's enrolment scripts read the Guard's IDs from this file; the
# controller writes it into /data (sac_controller/nsr_env.py).
RUN ln -s /data/nest-guard-controller/sac/nsr.env /etc/nest-secure-resurrection.env

COPY app/secure_alarm_companion/controller/sac_controller /opt/sac/controller/sac_controller
COPY app/secure_alarm_companion/rootfs/ /

ENV S6_CMD_WAIT_FOR_SERVICES_MAXTIME=0 \
    TZ=UTC \
    S6_BEHAVIOUR_IF_STAGE2_FAILS=2 \
    PYTHONDONTWRITEBYTECODE=1
LABEL io.hass.type="app" \
      io.hass.name="Secure Alarm Companion" \
      io.hass.version="${BUILD_VERSION}" \
      io.hass.arch="${BUILD_ARCH}" \
      io.hass.url="https://github.com/timmead/nest-secure-home-assistant"
ENTRYPOINT ["/init"]
