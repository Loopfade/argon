# Scoped certificate verification fixture

`check_extra_constraints.cc.in` is the unchanged `CheckExtraConstraints` method
from `net/cert/cert_verify_proc_builtin.cc`. It uses Chromium's BSD license,
reproduced in `../homepage/LICENSE.chromium`.
`check_upstream_patches.py` compares it with the Chromium revision in `build-lock.json`.

The CMake test applies the production patch to this method and compiles it with
the pinned BoringSSL. Only its surrounding delegate and Chromium buffer/CIDR
types are adapted. This catches accidental execution of the generic all-SAN
check before or after Argon's hostname check.

`multi-san.pem` is a synthetic, self-signed leaf with `bank.ru`, `www.bank.ru`,
`other.com` and the documentation IP `192.0.2.1`. No private key is retained in
the repository. The test supplies a candidate path ending in the pinned root
to exercise post-path trust restrictions with each of the pinned 2022 and 2024
issuing certificates; it does not claim that this test leaf was signed by either
issuer or replace Chromium's path validation. Negative candidate paths exercise
direct root issuance, changed issuer DER, extra intermediates, an intermediate
used as a trust anchor, and a different root. The tests also retain domain,
SAN, IP, pooling and existing path-error regressions. Intermediate expiry is
exercised by preserving a validity error at the issuer index for each pinned
issuer, with an independent allowed candidate through the other issuer. This
is not an end-to-end date-shifted TLS handshake test.
