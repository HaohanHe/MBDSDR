package mbdsdr.app

import android.app.Activity
import android.content.Context
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import io.flutter.plugin.common.EventChannel

/**
 * 环境光传感器桥（EventChannel `mbdsdr/light`）：把 TYPE_LIGHT 的 lux 读数推给 Dart，
 * 仅用于星图「夜间模式」亮度自适应。没有光线传感器的设备 onListen 时如实报
 * unavailable，不伪造读数。
 */
class LightSensorBridge(private val activity: Activity) : EventChannel.StreamHandler {
    private var manager: SensorManager? = null
    private var listener: SensorEventListener? = null

    override fun onListen(arguments: Any?, events: EventChannel.EventSink) {
        val sm = activity.getSystemService(Context.SENSOR_SERVICE) as? SensorManager
        val sensor: Sensor? = sm?.getDefaultSensor(Sensor.TYPE_LIGHT)
        if (sm == null || sensor == null) {
            events.error("unavailable", "no ambient light sensor on this device", null)
            return
        }
        val l = object : SensorEventListener {
            override fun onSensorChanged(event: SensorEvent) {
                val v = event.values
                if (v != null && v.isNotEmpty()) {
                    try {
                        events.success(v[0].toDouble())
                    } catch (_: Throwable) {
                    }
                }
            }

            override fun onAccuracyChanged(sensor: Sensor?, accuracy: Int) {}
        }
        manager = sm
        listener = l
        try {
            sm.registerListener(l, sensor, SensorManager.SENSOR_DELAY_NORMAL)
        } catch (t: Throwable) {
            manager = null
            listener = null
            events.error("sensor_error", t.message ?: "registerListener failed", null)
        }
    }

    override fun onCancel(arguments: Any?) {
        unregister()
    }

    fun dispose() {
        unregister()
    }

    private fun unregister() {
        val m = manager
        val l = listener
        if (m != null && l != null) {
            try {
                m.unregisterListener(l)
            } catch (_: Throwable) {
            }
        }
        manager = null
        listener = null
    }
}
