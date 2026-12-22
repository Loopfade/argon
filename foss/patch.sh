#!/bin/bash
# Titanium GMS adaptations only. Keep the Argon toolchain.
# gms
sed -i 's|google_play_services_package = "//third_party/android_deps"|google_play_services_package = "//foss"|' build/config/android/config.gni
sed -i -E -e '/^ +\w+\("com_google_android_play_\w+"\) \{$/,/^ {2,4}\}$/{s|^( +)\w+(\("\w+"\)) \{$|\1java_group\2 { deps = [ "//foss:stubs_java" ] }|;t;d}' -e '/^ +\w+\("(\w*mlkit\w*|com_google_ar_impress_java)"\) \{$/,/^ {2,4}\}$/{s|^( +)\w+(\("\w+"\)) \{$|\1java_group\2 { deps = [] }|;t;d}' third_party/android_deps/BUILD.gn
sed -i 's/protected int checkGooglePlayServicesAvailable(final Context context) {/& if (true) return ConnectionResult.SERVICE_MISSING;/;s/public boolean canUseGooglePlayServices(final UserRecoverableErrorHandler errorHandler) {/& if (true) return false;/' components/externalauth/android/java/src/org/chromium/components/externalauth/ExternalAuthUtils.java
sed -i 's/apiException.getStatus().getConnectionResult();/null;/' chrome/browser/password_manager/android/java/src/org/chromium/chrome/browser/password_manager/PasswordManagerAndroidBackendUtil.java

sed -i 's/if (sUseGmsCoreLocationProvider/if (false \&\& sUseGmsCoreLocationProvider/' services/device/geolocation/android/java/src/org/chromium/device/geolocation/LocationProviderFactory.java

sed -i '/^ *sCredManSupport =$/,/PARALLEL_WITH_FIDO_2;$/{s/sCredManSupport =$/sCredManSupport = CredManSupport.FULL_UNLESS_INAPPLICABLE;/;t;d}' components/webauthn/android/java/src/org/chromium/components/webauthn/cred_man/CredManSupportProvider.java
sed -i -e '/private static final class FidoClient extends GmsClient<Interface> {/,/^ \{4\}}$/{s/private static final class FidoClient extends GmsClient<Interface> {/private abstract static class FidoClient implements Api.Client { public static class Builder extends Api.AbstractClientBuilder<FidoClient, ApiOptions.NoOptions> { Builder(String descriptor, String startServiceAction, int apiId) {} } }/;t;d}' -e '/^ *return doRead($/,/\.build());$/{s/return doRead($/args.recycle(); return com.google.android.gms.tasks.Tasks.forException(new UnsupportedOperationException("FIDO2 API not available in this build"));/;t;d}' -e 's/, new ApiExceptionMapper());/);/' components/webauthn/android/java/src/org/chromium/components/webauthn/Fido2ApiCall.java

sed -i 's/BrowserMediaRouter router = new BrowserMediaRouter(nativeMediaRouterAndroidBridge);/& if (true) return router;/' components/media_router/browser/android/java/src/org/chromium/components/media_router/BrowserMediaRouter.java

sed -i '/FaceDetectionImplGmsCore.java",\|TextDetectionImpl.java",/d' services/shape_detection/BUILD.gn
sed -i 's/new FaceDetectionImplGmsCore(options)/new FaceDetectionImpl(options)/' services/shape_detection/android/java/src/org/chromium/shape_detection/FaceDetectionProviderImpl.java
sed -i 's/TextDetectionImpl.create()/null/' services/shape_detection/android/java/src/org/chromium/shape_detection/InterfaceRegistrar.java

sed -i '/^ *xr_module_desc,$/d' chrome/android/modules/chrome_feature_modules.gni
grep -Fq 'if (true) return ConnectionResult.SERVICE_MISSING;' components/externalauth/android/java/src/org/chromium/components/externalauth/ExternalAuthUtils.java || { echo 'Missing FOSS adaptation: ExternalAuthUtils' >&2; exit 1; }
grep -Fq 'if (false && sUseGmsCoreLocationProvider' services/device/geolocation/android/java/src/org/chromium/device/geolocation/LocationProviderFactory.java || { echo 'Missing FOSS adaptation: LocationProviderFactory' >&2; exit 1; }
grep -Fq 'abstract static class FidoClient implements Api.Client' components/webauthn/android/java/src/org/chromium/components/webauthn/Fido2ApiCall.java || { echo 'Missing FOSS adaptation: Fido2ApiCall' >&2; exit 1; }
