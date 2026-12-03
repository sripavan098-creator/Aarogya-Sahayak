# Android WorkManager sample

This is a minimal, buildable Android module that drains the shared `arogya.db`
outbox. It is a sample, not part of the Python CI: the runner has no Android SDK.

## Files

- `app/src/main/java/org/zenith/arogya/SmsWorker.kt` reads pending rows and sends
  them with `SmsManager`.
- `app/src/main/java/org/zenith/arogya/SmsScheduler.kt` enqueues the worker with
  a `NetworkType.CONNECTED` constraint.
- `app/src/main/AndroidManifest.xml` declares `SEND_SMS` and
  `ACCESS_NETWORK_STATE`.

## Use

1. Build `arogya.db` with `make ingest`.
2. Copy it to `app/src/main/assets/arogya.db`.
3. On first launch, copy the asset to `filesDir` (see `docs/ANDROID.md`).
4. Request `SEND_SMS` at runtime.
5. Call `SmsScheduler.enqueue(context)` after a referral is queued.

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
