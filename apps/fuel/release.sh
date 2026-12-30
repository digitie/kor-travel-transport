#!/usr/bin/env bash
# The generated Gradle APK is intermediate. Publish only the verified, signed output.
set -euo pipefail
cd "$(dirname "$0")"
[[ $(findmnt -no FSTYPE -T .) == ext4 ]]
: "${ANDROID_HOME:?}" "${FUEL_SIGN_DIR:?}" "${FUEL_OUTPUT_DIR:?}"
[[ $(findmnt -no FSTYPE -T "$FUEL_OUTPUT_DIR") == ext4 ]]
export NODE_ENV=production CI=1
tools="$ANDROID_HOME/build-tools/37.0.0"
expected=a4c6ea587a2bf546fffb0f6297fe64c3870e845bb20430edd7cf1677697f0d93
cert=$(keytool -exportcert -alias fuel -keystore "$FUEL_SIGN_DIR/signing.p12" -storepass:file "$FUEL_SIGN_DIR/pass" | sha256sum)
[[ ${cert%% *} == "$expected" ]]
node --env-file-if-exists=.env.local -e "if (!process.env.EXPO_PUBLIC_VWORLD_API_KEY?.trim()) process.exit(1)"
npx --no-install expo prebuild --platform android --no-install
package_id=$(node scripts/check-android-package.mjs)
(cd android && ./gradlew :app:assembleRelease -PreactNativeArchitectures=arm64-v8a,x86_64 --max-workers=5)
stage=$(mktemp -d "$FUEL_OUTPUT_DIR/.fuel.XXXXXXXX")
trap 'rm -f "$stage/app.apk" "$stage/app.apk.idsig"; rmdir "$stage"' EXIT
"$tools/apksigner" sign --ks "$FUEL_SIGN_DIR/signing.p12" --ks-key-alias fuel --ks-pass "file:$FUEL_SIGN_DIR/pass" --out "$stage/app.apk" android/app/build/outputs/apk/release/app-release.apk
"$tools/apksigner" verify --print-certs "$stage/app.apk" | grep -F "certificate SHA-256 digest: $expected"
badging=$("$tools/aapt" dump badging "$stage/app.apk")
[[ "$badging" == "package: name='$package_id' "* ]]
mv "$stage/app.apk" "$FUEL_OUTPUT_DIR/Fuel.apk"
sha256sum "$FUEL_OUTPUT_DIR/Fuel.apk"
