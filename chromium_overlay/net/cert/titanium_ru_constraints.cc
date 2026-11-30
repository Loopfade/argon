// Copyright 2026 Titanium RU contributors
// SPDX-License-Identifier: GPL-2.0-only

#include "net/cert/titanium_ru_constraints.h"

namespace net {

bssl::CertificateTrust TitaniumRussianIntermediateTrustStore::GetTrust(
    const bssl::ParsedCertificate* certificate) {
  auto trust = bssl::TrustStoreCollection::GetTrust(certificate);
  // The builder stops at trusted certificates. Keep these issuers in the
  // path so it can reach the scoped root and verify each signature and date.
  if ((trust.IsTrustAnchor() || trust.IsTrustLeaf()) &&
      IsArgonRussianIntermediate(*certificate)) {
    return bssl::CertificateTrust::ForUnspecified();
  }
  return trust;
}

}  // namespace net
