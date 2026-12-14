#!/bin/sh
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
BUILD="$ROOT/android/build"
SDK="${ANDROID_SDK_ROOT:-/usr/lib/android-sdk}"
BT="${ANDROID_BUILD_TOOLS:-$SDK/build-tools/debian}"
KEY="${SOURCE_CHECK_KEYSTORE:-$ROOT/android/sourcecheck-release.jks}"
export SOURCE_CHECK_KEYSTORE_PASS="${SOURCE_CHECK_KEYSTORE_PASS:-sourcecheck}"
export SOURCE_CHECK_KEY_PASS="${SOURCE_CHECK_KEY_PASS:-sourcecheck}"
KEY_ALIAS="${SOURCE_CHECK_KEY_ALIAS:-sourcecheck}"
python3 "$ROOT/build_support.py" version
if [ "${SOURCE_CHECK_RELEASE:-0}" = "1" ] && [ ! -f "$KEY" ]; then
  echo 'Release build requires the original keystore; refusing a throwaway signature' >&2
  exit 2
fi
# Re-create deterministic, version-matched Chaquopy assets unless a cached
# staging tree is present (CI uses the committed cache; local builds regenerate).
ST="$ROOT/runtime/staging"
if [ "${SKIP_RUNTIME_PREPARE:-0}" = "1" ] && [ -f "$ST/assets/chaquopy/build.json" ]; then
  printf 'Using cached Chaquopy staging: %s\n' "$ST"
else
  python3 "$ROOT/prepare_runtime.py"
fi
rm -rf "$BUILD"
mkdir -p "$BUILD/classes" "$BUILD/dex" "$BUILD/apk/res" "$BUILD/apk/assets" "$BUILD/apk/lib/arm64-v8a"
ANDROID_JAR="$SDK/platforms/android-23/android.jar"
CP="$ANDROID_JAR:$ST/chaquopy_java.jar:$ST/annotations.jar"
javac -encoding UTF-8 -source 8 -target 8 -classpath "$CP" -d "$BUILD/classes" \
  "$ROOT/android/src/com/yg/sourcecheck/"*.java
# dx 1.16 cannot desugar invokedynamic: guard every class before dexing.
for cls in com.yg.sourcecheck.MainActivity com.yg.sourcecheck.CheckService com.yg.sourcecheck.RunGuardService com.yg.sourcecheck.BatchQueue com.yg.sourcecheck.WorkerLifecycle com.yg.sourcecheck.MediaDecodeProbe com.yg.sourcecheck.MediaProgressPolicy com.yg.sourcecheck.SourceImportPolicy; do
  javap -classpath "$BUILD/classes:$ST/chaquopy_java.jar:$ST/annotations.jar" -c -p "$cls" | grep -qi invokedynamic && { echo "Unsupported invokedynamic in $cls" >&2; exit 10; } || true
done
"$BT/dx" --dex --min-sdk-version=26 --output="$BUILD/dex/classes.dex" \
  "$BUILD/classes" "$ST/chaquopy_java.jar" "$ST/annotations.jar"
cp -R "$ROOT/android/res/." "$BUILD/apk/res/"
cp -R "$ST/assets/." "$BUILD/apk/assets/"
# Repack the CURRENT checker even when runtime binaries came from the cache.
python3 "$ROOT/build_support.py" sync --assets "$BUILD/apk/assets/chaquopy"
cp -R "$ST/lib/." "$BUILD/apk/lib/"
cp "$ROOT/android/AndroidManifest.xml" "$BUILD/AndroidManifest.xml"
"$BT/aapt" package -f -M "$BUILD/AndroidManifest.xml" -I "$ANDROID_JAR" \
  -S "$BUILD/apk/res" -A "$BUILD/apk/assets" -0 imy -0 so -F "$BUILD/unsigned.apk"
cd "$BUILD/dex"
zip -q "$BUILD/unsigned.apk" classes.dex
cd "$BUILD/apk"
zip -q -r "$BUILD/unsigned.apk" lib
if [ ! -f "$KEY" ]; then
  keytool -genkeypair -keystore "$KEY" -storepass:env SOURCE_CHECK_KEYSTORE_PASS -keypass:env SOURCE_CHECK_KEY_PASS \
    -alias "$KEY_ALIAS" -keyalg RSA -keysize 2048 -validity 10000 \
    -dname 'CN=SourceCheck, OU=Mobile, O=Local, L=Local, C=CN' >/dev/null 2>&1
fi
"$BT/zipalign" -f 4 "$BUILD/unsigned.apk" "$BUILD/aligned.apk"
"$BT/apksigner" sign --ks "$KEY" --ks-key-alias "$KEY_ALIAS" \
  --ks-pass env:SOURCE_CHECK_KEYSTORE_PASS --key-pass env:SOURCE_CHECK_KEY_PASS \
  --out "$ROOT/源体检.apk" "$BUILD/aligned.apk"
"$BT/apksigner" verify --verbose "$ROOT/源体检.apk"
if [ "${SOURCE_CHECK_RELEASE:-0}" = "1" ]; then
  python3 "$ROOT/build_support.py" verify --apk "$ROOT/源体检.apk" --tools "$BT" --release
else
  python3 "$ROOT/build_support.py" verify --apk "$ROOT/源体检.apk" --tools "$BT"
fi
printf '\nAPK ready: %s\n' "$ROOT/源体检.apk"
