# Android integration

The Python pipeline and the Android app share one SQLite file: `arogya.db`. The
app does not need to re-implement the safety gate or the retriever if it bundles
the Python runtime; it only needs to read the `sms_outbox` table and send the
pending referrals.

The sample in `android/` is a minimal WorkManager worker. It is not compiled in
this repository's CI because there is no Android SDK in the runner.

## What the app needs

- `SEND_SMS` permission, requested at runtime on Android 6+.
- `ACCESS_NETWORK_STATE` for the WorkManager constraint.
- The `arogya.db` file in the app's private `filesDir`.
- WorkManager (`androidx.work:work-runtime-ktx`).

## Flow

1. The Python pipeline writes a referral row with `status='pending'`.
2. `MainActivity` copies the bundled database and calls
   `SmsScheduler.enqueue(context)`.
3. WorkManager waits for `NetworkType.CONNECTED`.
4. `SmsWorker` reads up to 20 pending rows and calls `SmsManager.sendTextMessage`.
5. On success the row becomes `status='sent'` with `sent_at` and `attempts+1`.
6. On failure the row stays `pending` with `last_error` and `attempts+1`, so a
   later run retries it.

## Bundling the database

Put the built `arogya.db` in `app/src/main/assets/`. Copy it once on first launch:

```kotlin
val dbFile = File(filesDir, "arogya.db")
if (!dbFile.exists()) {
    assets.open("arogya.db").use { input ->
        dbFile.outputStream().use { output -> input.copyTo(output) }
    }
}
```

Never open the asset directly; SQLite needs a writable file.

## Alternatives

- **File-drop transport**: the Python side writes one JSON file per message with
  `FileDropTransport`. The app can read those files instead of the SQLite table.
- **Termux**: `TermuxSmsTransport` calls `termux-sms-send -n <phone> <payload>`.
  This is useful for a demo on a real phone without building an APK.
- **Chaquopy**: embed the Python pipeline and call it from Kotlin. Keep the same
  `sms_outbox` schema so the worker does not change.

## Testing checklist

- [ ] Airplane mode on: the row stays pending.
- [ ] Network returns: the row becomes sent.
- [ ] Missing phone: the row stays pending with a clear `last_error`.
- [ ] App restart: pending rows survive.
- [ ] 20+ rows: the worker drains in batches without duplicates.
