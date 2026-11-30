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
    && ./bootstrap

# 3c. Per-role listen port (WYSE_LISTEN_PORT) so the three roles can share one
# container; see docs/decisions/0001-three-roles-one-container.md. Touches
# openweave-src/ and owner-service/, so it is applied from /build.
RUN cd /build && git apply /build/sac-patches/0001-listen-address.patch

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

FROM ubuntu:22.04
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    libstdc++6 libsqlite3-0 libssl3 iproute2 python3 python3-six \
    && rm -rf /var/lib/apt/lists/*

COPY --from=builder /build/owner-service/owner-service-v2 /usr/local/bin/owner-service-v2
COPY --from=builder /build/openweave-build/src/tools/weave/weave /usr/local/bin/weave
COPY --from=builder /build/upstream/server/owner-service/*.py /opt/sac/upstream/owner-service/
# Upstream's install layout (NSR_INSTALL_DIR default): enrollment scripts with
# the openweave package beside them. Upstream scripts put this directory on
# sys.path themselves.
COPY --from=builder /build/upstream/server/enrollment/*.py /opt/nest-guard-enrollment/
COPY --from=builder /build/openweave-src/src/device-manager/python/openweave /opt/nest-guard-enrollment/openweave
COPY --from=builder /build/openweave-build/src/device-manager/python/.libs/_WeaveDeviceMgr.so /opt/nest-guard-enrollment/openweave/_WeaveDeviceMgr.so
# Upstream's hard-coded data root resolves into the app's /data volume.
RUN ln -s /data/nest-guard-controller /var/lib/nest-guard-controller
