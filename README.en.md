# SourceCheck

An Android diagnostic tool for TVBox / media-app *Spider* sources (`.py`). Import a source file, run its interfaces on-device against the real network, and get a structured verdict plus an exportable report.

[中文说明](README.md)

- Package: `com.yg.sourcecheck`
- Version: 2.6.7 (versionCode 42)
- Platform: Android 8.0+ (API 26), arm64-v8a

## Features

- **Import** — pick one `.py` file, several at once, or a whole folder. `.json` / `.txt` companions are stored alongside under their original names.
- **Live checks** — calls `init` / `homeContent` / `categoryContent` / `searchContent` / `detailContent` / `playerContent` and records the real response or failure for every step.
- **Six-state verdict** — usable / partially usable / unverified / environment error / needs configuration / likely dead, each with a `reason_code` and a readable next action.
- **Media probing** — optional, rate-limited HTTP probing. Deep verification additionally fetches one HLS segment and runs an Android MediaPlayer decode smoke test (muted, max 8 s).
- **Reports** — export JSON results and the native error log. Media URLs and request-header values are never written into reports.
- **Batch queue** — reuse one worker per batch or isolate one worker per source; a timed-out worker is recycled and the batch continues.

## Evidence model

The tool keeps evidence levels strictly separate so that "the API answered" is never reported as "it plays":

| Observation | What it actually proves |
| --- | --- |
| Interface call succeeded | The endpoint returned structurally valid data |
| Media HTTP succeeded | A valid response body (e.g. 206/200) was received |
| HLS segment valid | The first segment downloaded; other segments may still fail |
| Decode smoke passed | MediaPlayer advanced or rendered a frame; full playback is still unverified |

`media_decoding_verified` stays `false` by default and is only set when real rendering evidence exists. An HTTP 403 is classified as *media access restricted* only when it occurs during the playback stage — it is never treated as proof that the source is dead.

## Architecture

```
android/src/com/yg/sourcecheck/   Java: UI, import, batch queue, worker lifecycle, media smoke test
android/src/main/assets/python/   Python: spider_check.py, executed inside the Chaquopy process
tests/                            Python and pure-Java regression tests
runtime/wheels/                   Android / CPython 3.10 dependency wheels
runtime/staging/                  Cached Chaquopy 17.2.0 + CPython 3.10 runtime (used by CI)
verification-2.6.7/               Build and verification material for this release
```

Source code is loaded in a separate `:spider_worker` process; timeouts are reaped by the parent.

## Build

Requires a JDK, the Android SDK (`aapt`, `dx`, `zipalign`, `apksigner`) and Python 3.

```sh
./build_apk.sh
```

By default the script regenerates the Chaquopy runtime through `prepare_runtime.py`, which needs the upstream Chaquopy 17.2.0 artifacts (paths are set in `ART` inside that script). With `SKIP_RUNTIME_PREPARE=1` it reuses the committed `runtime/staging/` cache instead — this is what CI does. Even when reusing that cache, the build repackages the current Python checker and verifies it matches the APK.

Optional environment variables: `ANDROID_SDK_ROOT` and `ANDROID_BUILD_TOOLS`.

Signing: no release keystore is shipped. A local build generates a fresh self-signed certificate, so it cannot upgrade-install over a build signed with the project's historical key. Tag-based releases require the encrypted GitHub keystore secret; without it, the release build fails instead of silently using a throwaway key.

## Test

```sh
python3 -m unittest discover -s tests -p 'test_*.py'
sh tests/run_java_tests.sh
```

Current baseline: 120 Python tests and 4,263 Java assertions. Builds validate that the manifest, UI, Python checker, and release tag use the same version; APK verification also compares the packaged checker with the current source.

CI runs both suites on every push. Only a matching version tag builds an APK and publishes a GitHub Release. The tag, manifest, UI version, and Python checker version must match. A release build fails if the encrypted signing keystore secret is missing; it never silently falls back to a temporary key.

## Disclaimer

This is a **diagnostic tool**. It bundles no sources, streams, or site credentials. Use it only against content you own or are authorized to test; you are responsible for how you use it.
