# 0002: Fixes needed to build upstream's owner service on Ubuntu 22.04

Status: accepted. Verified on linux/amd64 (Docker Desktop on a Mac Mini). The
linux/arm64 build is verified by the CI `ubuntu-24.04-arm` job, not locally.

## Context

Upstream's `server/Dockerfile` (pinned in `upstream.lock`) did not build as
written on `ubuntu:22.04`. The failures appeared one after another; each is
recorded here with its cause and fix. No pinned commit was changed and no
upstream source file was edited, except one Makefile.am patch (item 5).

## Failures and fixes

1. Vendored OpenSSL: `Can't locate Text/Template.pm`. OpenWeave's vendored
   OpenSSL 1.1.0e bundles Text::Template under
   `external/perl/Text-Template-1.46/lib`, but that `lib` directory is excluded
   by `third_party/openssl/.gitignore` (`lib`), so it is missing from the git
   checkout. Fix: install `libtext-template-perl` in the builder image.
2. `fatal error: Weave/Support/WeaveFaultInjection.h: No such file`. The
   `src/include` header tree is only assembled by `make -C src/include`, which
   needs `.local-version` (a top-level target) and the generated
   `src/lib/support/ASN1OID.h`. Upstream's step list skips these. Fix: run
   `make .local-version`, `make -C src/lib/support` and `make -C src/include`
   before `make -C src/lib`.
3. `/usr/bin/env: 'python': No such file or directory` while generating
   `ASN1OID.h` (it also left an empty header behind that later broke the
   compile with `'OID' has not been declared`). Fix: install `python-is-python3`.
   It must be present before `configure`, otherwise the Python device manager
   is not configured.
4. `make -C src/device-manager` has no Makefile; the Python device manager
   lives in `src/device-manager/python`. Fix: build that directory. Its output,
   `.libs/_WeaveDeviceMgr.so`, matches the path the final image copies.
5. `No rule to make target 'mock_device-MockTunnelServer.o'`. Upstream's
   `openweave-core.patch` adds `GuardEnrollment.cpp` to `mock_device_SOURCES`
   but `MockTunnelServer.cpp`, which it copies in, is never listed. Fix:
   `app/secure_alarm_companion/patches/mock-device-tunnel-server.patch` adds it
   (Apache-2.0 header), applied after upstream's patch, followed by a second
   `./bootstrap` to regenerate `Makefile.in`.
6. Linking `owner-service-v2` failed with missing `libWeaveTestCommon.a`,
   `libMockBlePlatformDelegate.a`, `libMockBleApplicationDelegate.a`. Fix: add
   them to the explicit `make -C src/test-apps` target list.

## Result

The amd64 build completes in about 2.5 minutes on 12 cores; the image is 233 MB
and passes `app/tests/smoke.sh`. The compiler emits warnings (for example
format truncation in `CertUtils.cpp`) that upstream's `-Wno-error` hides.

## Pinned nestlabs dependencies

The four nestlabs third-party repos (nlassert, nlfaultinjection, nlio,
nlunit-test) were cloned at moving HEAD. They are now pinned in `upstream.lock`
(NLASSERT_COMMIT, NLFAULTINJECTION_COMMIT, NLIO_COMMIT, NLUNIT_TEST_COMMIT) to
the commits the first successful build used, and the Dockerfile fetches each at
its SHA.
