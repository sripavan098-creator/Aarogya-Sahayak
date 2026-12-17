package org.zenith.arogya

import android.Manifest
import android.app.Activity
import android.content.pm.PackageManager
import android.database.sqlite.SQLiteDatabase
import android.os.Build
import android.os.Bundle
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView
import java.io.File

/** Minimal launcher: installs the bundled database and queues the outbox drain. */
class MainActivity : Activity() {

    private lateinit var status: TextView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        status = TextView(this).apply {
            textSize = 17f
            setPadding(0, 0, 0, 32)
        }

        val install = Button(this).apply {
            text = getString(R.string.install_db)
            setOnClickListener { status.text = installDatabase() }
        }
        val send = Button(this).apply {
            text = getString(R.string.send_sms)
            setOnClickListener {
                requestSmsPermission()
                SmsScheduler.enqueue(this@MainActivity)
                status.text = getString(R.string.sms_queued)
            }
        }

        val layout = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(64, 64, 64, 64)
            addView(status)
            addView(install)
            addView(send)
        }
        setContentView(layout)

        status.text = installDatabase()
        requestSmsPermission()
    }

    private fun installDatabase(): String {
        val target = File(filesDir, "arogya.db")
        if (!target.exists()) {
            try {
                assets.open("arogya.db").use { input ->
                    target.outputStream().use { output -> input.copyTo(output) }
                }
            } catch (exc: Exception) {
                return getString(R.string.db_missing)
            }
        }
        val count = pendingCount()
        return if (count >= 0) {
            getString(R.string.db_ready, count)
        } else {
            getString(R.string.db_no_outbox)
        }
    }

    private fun pendingCount(): Int {
        val dbFile = File(filesDir, "arogya.db")
        if (!dbFile.exists()) return -1
        return try {
            val db = SQLiteDatabase.openDatabase(dbFile.path, null, SQLiteDatabase.OPEN_READONLY)
            try {
                val cursor = db.rawQuery(
                    "SELECT COUNT(*) FROM sms_outbox WHERE status='pending'",
                    null,
                )
                try {
                    if (cursor.moveToFirst()) cursor.getInt(0) else -1
                } finally {
                    cursor.close()
                }
            } finally {
                db.close()
            }
        } catch (exc: Exception) {
            -1
        }
    }

    private fun requestSmsPermission() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M &&
            checkSelfPermission(Manifest.permission.SEND_SMS) != PackageManager.PERMISSION_GRANTED
        ) {
            requestPermissions(arrayOf(Manifest.permission.SEND_SMS), SMS_REQUEST)
        }
    }

    companion object {
        private const val SMS_REQUEST = 1001
    }
}
