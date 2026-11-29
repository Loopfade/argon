import importlib.util
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("patch", ROOT / "scripts/apply_scoped_ca.py")
patch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(patch)


class PatchTests(unittest.TestCase):
    def verifier(self):
        return ('#include "net/cert/time_conversions.h"\n'
                + patch.VERIFIER_TRUST_STORE_ANCHOR + "\n"
                + patch.VERIFIER_ANCHOR)

    def profile(self):
        return (
            '#include "chrome/browser/net/profile_network_context_service.h"\n'
            '#include "net/cert/asn1_util.h"\n'
            'void observe() {\n'
            + patch.PROFILE_PREF_OBSERVER_ANCHOR
            + '\n}\nvoid register_prefs() {\n'
            + patch.PROFILE_PREF_REGISTRATION_ANCHOR
            + '\n}\nvoid policy() {\n'
            + patch.PROFILE_ANCHOR
            + '\n}\n'
        )

    def test_idempotent(self):
        for transform, source in [
            (patch.patch_profile, self.profile()),
            (patch.patch_verifier, self.verifier()),
            (patch.patch_spdy_session, '#include "net/cert/cert_verify_result.h"\n' + patch.SPDY_ANCHOR),
            (
                patch.patch_gn,
                '    "cert/cert_verify_proc_builtin.h",\n'
                '    "cert/cert_verify_proc_builtin_unittest.cc",',
            ),
            (
                patch.patch_chrome_net_gn,
                '    "profile_network_context_service.h",',
            ),
            (
                patch.patch_titanium_chrome_java_sources,
                '  "java/src/org/chromium/chrome/browser/privacy/settings/'
                'PrivacySettingsExt.java",',
            ),
            (
                patch.patch_chrome_android_gn,
                '  generate_jni("chrome_jni_headers") {\n    sources = [',
            ),
            (
                patch.patch_titanium_chrome_resources,
                '  "java/res/xml/privacy_preferences_ext.xml",',
            ),
            (
                patch.patch_titanium_android_cc_sources,
                "android_cc_ext_full_path_sources = [\n]",
            ),
            (
                patch.patch_titanium_android_cc_deps,
                "android_cc_ext_full_path_deps = [\n]",
            ),
            (
                patch.patch_titanium_privacy_preferences,
                "<PreferenceScreen>\n</PreferenceScreen>",
            ),
        ]:
            with self.subTest(transform=transform.__name__):
                value = transform(source)
                self.assertEqual(value, transform(value))

    def test_profile_patch_avoids_unsafe_pointer_arithmetic(self):
        value = patch.patch_profile(self.profile())

        self.assertIn(
            "base::ToVector(base::span(net::kTitaniumRussianRootDer))",
            value,
        )
        self.assertNotIn(
            "kTitaniumRussianRootDer + sizeof",
            value,
        )

    def test_profile_patch_registers_observes_and_reads_list_pref(self):
        value = patch.patch_profile(self.profile())

        self.assertIn("argon::RegisterRussianCaPrefs(registry)", value)
        self.assertIn("pref_change_registrar_.Add(argon::prefs::kRussianCaAdditionalDomains", value)
        self.assertIn("argon::prefs::kRussianCaBuiltInZonePrefs", value)
        self.assertIn("argon::GetRussianCaPermittedDnsNames(prefs)", value)
        self.assertIn("if (!argon_permitted_dns_names.empty())", value)

    def test_verifier_uses_per_instance_dynamic_constraints(self):
        value = patch.patch_verifier(self.verifier())

        self.assertIn("*additional_constraints_", value)
        self.assertIn("titanium_permitted_dns_names", value)
        self.assertIn("IsTitaniumRussianRoot", value)

    def test_verifier_applies_chain_policy_to_pinned_root_and_issuers(self):
        value = patch.patch_verifier(self.verifier())
        self.assertIn("TitaniumRussianIntermediateTrustStore trust_store_;", value)
        self.assertIn("RequiresTitaniumRussianRootConstraints(certs)", value)
        self.assertIn("CheckTitaniumRussianRootConstraints(", value)
        header = (ROOT / "chromium_overlay/net/cert/titanium_ru_constraints.h").read_text()
        self.assertIn("certificates.size() != 3", header)
        self.assertIn("!IsTitaniumRussianRoot(*certificates.back())", header)
        self.assertIn("!IsArgonRussianIntermediate(*certificates[1])", header)
        self.assertIn("kDistrustedByTrustStore", header)
        bad = value.replace(
            "RequiresTitaniumRussianRootConstraints(certs)",
            "IsTitaniumRussianRoot(*root_cert)",
        )
        with self.assertRaises(ValueError):
            patch.patch_verifier(bad)

    def test_android_settings_integration_is_scoped_to_titanium_extensions(self):
        java = patch.patch_titanium_chrome_java_sources(
            '  "java/src/org/chromium/chrome/browser/privacy/settings/'
            'PrivacySettingsExt.java",'
        )
        xml = patch.patch_titanium_privacy_preferences(
            "<PreferenceScreen>\n</PreferenceScreen>"
        )

        self.assertIn("ArgonCertificateDomainsSettings.java", java)
        self.assertIn("ArgonCertificateDomainsSettings", xml)

    def test_android_settings_jni_uses_single_chrome_target(self):
        chrome_android_gn = patch.patch_chrome_android_gn(
            '  generate_jni("chrome_jni_headers") {\n    sources = ['
        )
        java_source = (
            "//titanium/chromium_src/chrome/android/java/src/org/chromium/"
            "chrome/browser/privacy/settings/ArgonCertificateDomainsSettings.java"
        )
        self.assertEqual(chrome_android_gn.count(java_source), 1)
        self.assertEqual(
            chrome_android_gn.count('generate_jni("chrome_jni_headers")'), 1
        )

        cc_deps = patch.patch_titanium_android_cc_deps(
            "android_cc_ext_full_path_deps = [\n]"
        )
        self.assertEqual(cc_deps.count("//chrome/android:chrome_jni_headers"), 1)
        self.assertNotIn("argon_certificate_domains_jni_headers", cc_deps)

        cc_sources = patch.patch_titanium_android_cc_sources(
            "android_cc_ext_full_path_sources = [\n]"
        )
        self.assertIn(
            '"//chrome/browser/android/argon_certificate_domains_settings.cc"',
            cc_sources,
        )
        self.assertNotIn(
            '"argon_certificate_domains_settings.cc"',
            cc_sources,
        )

        obsolete_target = (
            ROOT
            / "chromium_overlay/titanium/chromium_src/chrome/browser/android/BUILD.gn"
        )
        self.assertFalse(obsolete_target.exists())

        native_source = (
            ROOT
            / "chromium_overlay/chrome/browser/android/argon_certificate_domains_settings.cc"
        ).read_text()
        self.assertIn(
            "chrome/android/chrome_jni_headers/"
            "ArgonCertificateDomainsSettings_jni.h",
            native_source,
        )
        self.assertIn(
            "\nDEFINE_JNI(ArgonCertificateDomainsSettings)\n",
            native_source,
        )

    def test_missing_or_duplicate_anchor_fails(self):
        for source in ["", self.profile() + self.profile()]:
            with self.assertRaises(ValueError):
                patch.patch_profile(source)

    def test_modified_constraint_cannot_be_accepted_as_already_patched(self):
        bad = patch.patch_profile(self.profile()).replace(
            "GetRussianCaPermittedDnsNames(prefs)",
            "GetRussianCaAdditionalDomains(prefs)",
        )
        with self.assertRaises(ValueError):
            patch.patch_profile(bad)

    def test_modified_hostname_guard_cannot_be_accepted_as_already_patched(self):
        bad = patch.patch_verifier(self.verifier()).replace(
            '      CheckTitaniumRussianRootConstraints(\n'
            '          certs, errors, hostname_, titanium_permitted_dns_names);',
            '',
        )
        with self.assertRaises(ValueError):
            patch.patch_verifier(bad)

    def test_modified_path_trust_cannot_be_accepted_as_already_patched(self):
        bad = patch.patch_verifier(self.verifier()).replace(
            "  TitaniumRussianIntermediateTrustStore trust_store_;",
            "  bssl::TrustStoreCollection trust_store_;",
        )
        with self.assertRaises(ValueError):
            patch.patch_verifier(bad)

    def test_modified_pooling_guard_cannot_be_accepted_as_already_patched(self):
        source = '#include "net/cert/cert_verify_result.h"\n' + patch.SPDY_ANCHOR
        bad = patch.patch_spdy_session(source).replace(
            "!CanPoolTitaniumRussianRootConnection(",
            "CanPoolTitaniumRussianRootConnection(",
        )
        with self.assertRaises(ValueError):
            patch.patch_spdy_session(bad)

    def test_m154_extension_install_dialog_patch_is_retired_and_guarded(self):
        script = (ROOT / "patch.sh").read_text()

        self.assertNotIn(
            "DCHECK(view_android);/{/GetParentWebContents/!d",
            script,
        )
        self.assertNotIn(
            "view_android->GetWindowAndroid();|show_params->GetParentWindow();",
            script,
        )
        self.assertIn("DIALOG_SOURCE_SHA256_BEFORE", script)
        self.assertIn(
            "extension install dialog source changed unexpectedly",
            script,
        )

    def test_root_header_has_reviewed_bytes(self):
        self.assertEqual(
            (ROOT / "chromium_overlay/net/cert/titanium_ru_root.h").read_text(),
            patch.root_header(patch.load_root()),
        )

    def test_intermediates_are_only_chain_building_hints(self):
        value = patch.patch_profile(self.profile())
        self.assertEqual(value.count("all_certificates.push_back("), 2)
        for symbol in ("kArgonRussianSub2022Der", "kArgonRussianSub2024Der"):
            self.assertIn(
                "all_certificates.push_back(\n        base::ToVector(base::span(net::"
                + symbol + ")))",
                value,
            )
        self.assertEqual(value.count("trust_anchors_with_additional_constraints.push_back("), 1)
        self.assertNotIn("trust_anchors_with_enforced_constraints", value)
        self.assertNotIn("trust_anchors.push_back", value)

    def test_intermediate_header_has_reviewed_bytes(self):
        patch.validate_intermediate_header()

    def test_modified_intermediate_is_rejected(self):
        for name, _ in patch.INTERMEDIATE_CERTIFICATES:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                directory = Path(tmp)
                (directory / "certificates").mkdir()
                for filename in ["ministry-ca-lock.json"] + [
                    file for file, _ in patch.INTERMEDIATE_CERTIFICATES
                ]:
                    data = (ROOT / "certificates" / filename).read_text()
                    if filename == name:
                        lines = data.splitlines()
                        lines[1] = ("A" if lines[1][0] != "A" else "B") + lines[1][1:]
                        data = "\n".join(lines) + "\n"
                    (directory / "certificates" / filename).write_text(data)
                original = patch.ROOT
                try:
                    patch.ROOT = directory
                    with self.assertRaises(ValueError):
                        patch.load_intermediates()
                finally:
                    patch.ROOT = original

    def test_modified_root_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "certificates").mkdir()
            for name in ["ministry-ca-lock.json", "russian_trusted_root_ca.pem"]:
                data = (ROOT / "certificates" / name).read_text()
                if name.endswith(".pem"):
                    lines = data.splitlines()
                    lines[1] = ("A" if lines[1][0] != "A" else "B") + lines[1][1:]
                    data = "\n".join(lines) + "\n"
                (directory / "certificates" / name).write_text(data)
            original = patch.ROOT
            try:
                patch.ROOT = directory
                with self.assertRaises(ValueError):
                    patch.load_root()
            finally:
                patch.ROOT = original


if __name__ == "__main__":
    unittest.main()
