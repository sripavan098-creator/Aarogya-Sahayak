package org.zenith.arogya

import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.telephony.SmsManager
import androidx.work.Worker
import androidx.work.WorkerParameters
import java.io.File

/**
 * Drains pending referral rows from the shared arogya.db.
 *
 * The Python pipeline writes rows with status='pending'. This worker runs only
 * when WorkManager reports a connection, sends each row, and records success or
 * a retryable error. A failed row stays pending.
 */
class SmsWorker(context: Context, params: WorkerParameters) : Worker(context, params) {

    override fun doWork(): Result {
        val dbFile = File(applicationContext.filesDir, "arogya.db")
        if (!dbFile.exists()) return Result.failure()

        val database = SQLiteDatabase.openDatabase(
            dbFile.path,
            null,
            SQLiteDatabase.OPEN_READWRITE,
        )
        try {
            val cursor = database.rawQuery(
                "SELECT id, phone, payload FROM sms_outbox " +
                    "WHERE status='pending' ORDER BY id LIMIT 20",
                null,
            )
            try {
                val idIndex = cursor.getColumnIndexOrThrow("id")
                val phoneIndex = cursor.getColumnIndexOrThrow("phone")
                val payloadIndex = cursor.getColumnIndexOrThrow("payload")
                val smsManager = SmsManager.getDefault()

                while (cursor.moveToNext()) {
                    val id = cursor.getLong(idIndex)
                    val phone = cursor.getString(phoneIndex)
                    val payload = cursor.getString(payloadIndex)

                    if (phone.isNullOrBlank()) {
                        database.execSQL(
                            "UPDATE sms_outbox SET attempts=attempts+1, last_error=? WHERE id=?",
                            arrayOf<Any>("missing phone number", id),
                        )
                        continue
                    }

                    try {
                        smsManager.sendTextMessage(phone, null, payload, null, null)
                        database.execSQL(
                            "UPDATE sms_outbox SET status='sent', sent_at=datetime('now'), " +
                                "attempts=attempts+1, last_error=NULL WHERE id=?",
                            arrayOf<Any>(id),
                        )
                    } catch (exc: Exception) {
                        database.execSQL(
                            "UPDATE sms_outbox SET attempts=attempts+1, last_error=? WHERE id=?",
                            arrayOf<Any>(exc.message ?: "send failed", id),
                        )
                    }
                }
            } finally {
                cursor.close()
            }
        } finally {
            database.close()
        }
        return Result.success()
    }
}
