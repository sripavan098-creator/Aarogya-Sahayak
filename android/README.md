# Android WorkManager sample

This is a minimal, buildable Android module that drains the shared `arogya.db`
outbox. It is a sample, not part of the Python CI: the runner has no Android SDK.

## Files

- `app/src/main/java/org/zenith/arogya/MainActivity.kt` is the launcher. It
  copies `assets/arogya.db` into `filesDir`, shows the pending count, requests
  `SEND_SMS`, and queues the outbox drain.
- `app/src/main/java/org/zenith/arogya/SmsWorker.kt` reads pending rows and sends
  them with `SmsManager`.
- `app/src/main/java/org/zenith/arogya/SmsScheduler.kt` enqueues the worker with
  a `NetworkType.CONNECTED` constraint.
- `app/src/main/AndroidManifest.xml` declares `SEND_SMS`,
  `ACCESS_NETWORK_STATE`, and the launcher activity.

## Use

1. Build `arogya.db` with `make ingest`.
2. Copy it to `app/src/main/assets/arogya.db` with `make android-assets`.
3. Open `android/` in Android Studio and run the app.
4. Tap **Install database**, then **Send pending SMS**.
5. Grant the SMS permission when prompted.

The worker processes 20 rows per run. A failed row stays `pending` with
`last_error` and `attempts+1`; the next run retries it.

## Build

```bash
cd android
./gradlew assembleDebug
```

The Gradle wrapper is not committed. Run `gradle wrapper` once, or open the
folder in Android Studio. The sample targets SDK 35 and Kotlin 2.0.

## Alternatives

- File-drop: `FileDropTransport` writes JSON files; the app can read those.
- Termux: `TermuxSmsTransport` calls `termux-sms-send`.
- Chaquopy: embed the Python pipeline and keep the same outbox schema.

See `docs/ANDROID.md` for the full integration notes.
