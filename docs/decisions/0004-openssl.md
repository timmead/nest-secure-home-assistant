# 0004: OpenSSL for the OpenWeave build

Status: accepted. Verified on linux/amd64 (Docker Desktop on a Mac Mini). The
linux/arm64 build is not verified locally; the CI `ubuntu-24.04-arm` job must
confirm it.

## Context

OpenWeave's `configure` defaults to `--with-openssl=internal`, which builds a
vendored OpenSSL 1.1.0e (end of life since 2019) and links it statically into
`owner-service-v2`, `weave` and `_WeaveDeviceMgr.so`. The plan 1 review flagged
this because the owner service listens on the LAN. Ubuntu 22.04 ships OpenSSL
3.0.2 with security backports, and `configure.ac` accepts
`--with-openssl=<prefix>` to use an external build. This task measured whether
that works.

## Evidence

**Before (vendored copy).** In the builder stage of the unchanged Dockerfile:

```
OPENSSL_CPPFLAGS='-DWEAVE_WITH_OPENSSL=1 -I/build/openweave-build/third_party/openssl/x86_64-pc-linux-gnu/include'
OPENSSL_LDFLAGS='-L/build/openweave-build/third_party/openssl/x86_64-pc-linux-gnu'
OPENSSL_LIBS='-lcrypto'
third_party/openssl/x86_64-pc-linux-gnu/{libcrypto.a,libssl.a}   (built in-tree)
third_party/openssl/openssl.version: 1.1.0e
runtime image: ldd of owner-service-v2 and _WeaveDeviceMgr.so -> no dynamic libssl/libcrypto
```

The plan expected `nl_with_openssl='internal'` and an `OpenSSL 1.1.0e` string in
the binary. Neither line was present: `config.log` has no `nl_with_openssl`
variable, and `strings` finds no version banner (the linker drops it because
nothing references it). The in-tree build, the pinned `openssl.version` and the
absence of any dynamic libcrypto establish the same fact.

**After (`--with-openssl=/usr`, `libssl3` added to the runtime stage).** The
configure summary reports `OpenSSL compile flags: -I/usr/include`, `link flags:
-L/usr/lib`. `configure` and `make` succeeded with no source change.

```
app/tests/smoke.sh sac-ossl3:local                  -> SMOKE-OK
ldd owner-service-v2, _WeaveDeviceMgr.so, weave      -> libcrypto.so.3 (all three)
dpkg -l libssl3                                      -> 3.0.2-0ubuntu1.30
create_owner_pki_v2.py (exercises the weave tool)    -> PKI-OK
three roles in one container + app/tests/three-roles.sh -> S2-OK, 10 service-tun0 ULAs
```

The `sac-s2` container was reconstructed from ADR 0001 (its `docker run` was
never recorded). The identical run on the unchanged `sac-dev:local` image gave
the same result, so the harness is not the variable.

**Extra check, beyond the plan.** Upstream's simulated Guard
(`test_simulated_guard_enrollment.cpp`), built against each OpenSSL, ran against
the matching single-container service. Both builds behaved identically to ADR
0001's recorded result. The directory leg works (`CASE peer validation res=0`,
`Owner directory authenticated ... entries=5`), which exercises CASE ECDSA and
ECDH on OpenSSL 3. The gateway leg stops at `res=4087 (Certificate not trusted)`
for both, because a self-signed test Guard cannot chain to the production root.
In the OpenSSL 3 run the simulator was built against OpenSSL 3 too, so this
shows the stack works, not interoperability with a real Guard.

## Decision

The build uses the system OpenSSL: `--with-openssl=/usr` on the `configure` line,
and `libssl3` in the runtime `apt-get install`. `strings` is not in the runtime
image, so the version banner check was done via `ldd` and `dpkg`.

## What remains for the user

Nothing for the build. Ubuntu security updates now reach `libssl3` whenever the
image is rebuilt.

Not covered by these tests: a real Guard (spike S1), which exercises the tunnel,
WDM and pairing paths with production certificates under OpenSSL 3. The
arm64 build and the device-manager binding at runtime on the Green are
likewise unconfirmed. If S1 shows a regression, revert the two Dockerfile
changes; the vendored 1.1.0e then needs the exposure decision (accept it on the
LAN with the Weave ports never forwarded to the internet, block installation
until a fix exists, or a follow-up to vendor 1.1.1w).
