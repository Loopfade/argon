#!/bin/bash
# Titanium GMS adaptations only. Keep the Argon toolchain.
set -eu

require() {
  grep -Fq -- "$1" "$file" || { echo "Missing FOSS anchor in $file: $1" >&2; exit 1; }
}

require_removed() {
  local status=0
  grep -Fq -- "$1" "$file" || status=$?
  [[ $status == 1 ]] || { echo "Failed FOSS removal in $file: $1" >&2; exit 1; }
}

file=build/config/android/config.gni
sed -i 's|google_play_services_package = "//third_party/android_deps"|google_play_services_package = "//foss"|' "$file"
require 'google_play_services_package = "//foss"'

file=third_party/android_deps/BUILD.gn
sed -i -E -e '/^ +\w+\("com_google_android_play_\w+"\) \{$/,/^ {2,4}\}$/{s|^( +)\w+(\("\w+"\)) \{$|\1java_group\2 { deps = [ "//foss:stubs_java" ] }|;t;d}' -e '/^ +\w+\("(\w*mlkit\w*|com_google_ar_impress_java)"\) \{$/,/^ {2,4}\}$/{s|^( +)\w+(\("\w+"\)) \{$|\1java_group\2 { deps = [] }|;t;d}' "$file"
require 'java_group("com_google_android_play_app_update_java") { deps = [ "//foss:stubs_java" ] }'
require 'java_group("com_google_android_play_feature_delivery_java") { deps = [ "//foss:stubs_java" ] }'
require 'java_group("com_google_android_play_review_java") { deps = [ "//foss:stubs_java" ] }'
require 'java_group("com_google_android_play_core_common_java") { deps = [ "//foss:stubs_java" ] }'
require 'java_group("com_google_ar_impress_java") { deps = [] }'
require 'java_group("com_google_mlkit_common_java") { deps = [] }'
require 'java_group("com_google_mlkit_genai_common_java") { deps = [] }'
require 'java_group("com_google_mlkit_genai_prompt_java") { deps = [] }'
require 'java_group("com_google_mlkit_genai_schema_java") { deps = [] }'

file=components/externalauth/android/java/src/org/chromium/components/externalauth/ExternalAuthUtils.java
sed -i 's/protected int checkGooglePlayServicesAvailable(final Context context) {/& if (true) return ConnectionResult.SERVICE_MISSING;/;s/public boolean canUseGooglePlayServices(final UserRecoverableErrorHandler errorHandler) {/& if (true) return false;/' "$file"
require 'if (true) return ConnectionResult.SERVICE_MISSING;'
require 'canUseGooglePlayServices(final UserRecoverableErrorHandler errorHandler) { if (true) return false;'

file=chrome/browser/password_manager/android/java/src/org/chromium/chrome/browser/password_manager/PasswordManagerAndroidBackendUtil.java
sed -i 's/apiException.getStatus().getConnectionResult();/null;/' "$file"
require 'ConnectionResult connectionResult = null;'

file=services/device/geolocation/android/java/src/org/chromium/device/geolocation/LocationProviderFactory.java
sed -i 's/if (sUseGmsCoreLocationProvider/if (false \&\& sUseGmsCoreLocationProvider/' "$file"
require 'if (false && sUseGmsCoreLocationProvider'

file=components/webauthn/android/java/src/org/chromium/components/webauthn/cred_man/CredManSupportProvider.java
sed -i '/^ *sCredManSupport =$/,/PARALLEL_WITH_FIDO_2;$/{s/sCredManSupport =$/sCredManSupport = CredManSupport.FULL_UNLESS_INAPPLICABLE;/;t;d}' "$file"
require 'sCredManSupport = CredManSupport.FULL_UNLESS_INAPPLICABLE;'

file=components/webauthn/android/java/src/org/chromium/components/webauthn/Fido2ApiCall.java
sed -i -e '/private static final class FidoClient extends GmsClient<Interface> {/,/^ \{4\}}$/{s/private static final class FidoClient extends GmsClient<Interface> {/private abstract static class FidoClient implements Api.Client { public static class Builder extends Api.AbstractClientBuilder<FidoClient, ApiOptions.NoOptions> { Builder(String descriptor, String startServiceAction, int apiId) {} } }/;t;d}' -e '/^ *return doRead($/,/\.build());$/{s/return doRead($/args.recycle(); return com.google.android.gms.tasks.Tasks.forException(new UnsupportedOperationException("FIDO2 API not available in this build"));/;t;d}' -e 's/, new ApiExceptionMapper());/);/' "$file"
require 'abstract static class FidoClient implements Api.Client'
require 'FIDO2 API not available in this build'
require 'super(context, apiParams.mApi, ApiOptions.NO_OPTIONS);'

file=components/media_router/browser/android/java/src/org/chromium/components/media_router/BrowserMediaRouter.java
sed -i 's/BrowserMediaRouter router = new BrowserMediaRouter(nativeMediaRouterAndroidBridge);/& if (true) return router;/' "$file"
require 'new BrowserMediaRouter(nativeMediaRouterAndroidBridge); if (true) return router;'

file=services/shape_detection/BUILD.gn
require 'FaceDetectionImplGmsCore.java",'
require 'TextDetectionImpl.java",'
sed -i '/FaceDetectionImplGmsCore.java",\|TextDetectionImpl.java",/d' "$file"
require_removed 'FaceDetectionImplGmsCore.java",'
require_removed 'TextDetectionImpl.java",'

file=services/shape_detection/android/java/src/org/chromium/shape_detection/FaceDetectionProviderImpl.java
sed -i 's/new FaceDetectionImplGmsCore(options)/new FaceDetectionImpl(options)/' "$file"
require 'FaceDetection.MANAGER.bind(new FaceDetectionImpl(options), request);'

file=services/shape_detection/android/java/src/org/chromium/shape_detection/InterfaceRegistrar.java
sed -i 's/TextDetectionImpl.create()/null/' "$file"
require 'TextDetection impl = null;'

file=chrome/android/modules/chrome_feature_modules.gni
require 'xr_module_desc,'
sed -i '/^ *xr_module_desc,$/d' "$file"
require_removed 'xr_module_desc,'
