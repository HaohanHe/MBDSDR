package com.mbdsdr.spatial

import android.os.Handler
import android.os.Looper
import java.util.concurrent.CopyOnWriteArraySet

/**
 * 进程级前后台判定：任一窗口/Stage 的 Activity 处于 STARTED 就算前台。
 *
 * 进入沉浸 Stage 时工作台 Activity 停下、Stage 起来，计数不为零，不误停音频/SDR。
 * 关键收敛动作走前台/后台回调，不依赖 Compose 重组——Activity 被 STOP 后
 * Compose 帧时钟会暂停，仅靠状态变化驱动 effect 可能等不到执行。
 */
class AppLifecycle {
    private var started = 0
    private val foregroundActions = CopyOnWriteArraySet<() -> Unit>()
    private val backgroundActions = CopyOnWriteArraySet<() -> Unit>()
    private val mainHandler = Handler(Looper.getMainLooper())
    /** 窗口/Stage 切换与配置变更会有短暂的全停；延迟一点再执行后台收敛。 */
    private val backgroundRunnable = Runnable {
        val actions = synchronized(this) { backgroundActions.toList() }
        actions.forEach { runCatching { it() } }
    }

    fun isForeground(): Boolean = synchronized(this) { started > 0 }

    fun addForegroundAction(action: () -> Unit) {
        foregroundActions.add(action)
    }

    fun addBackgroundAction(action: () -> Unit) {
        backgroundActions.add(action)
    }

    fun removeForegroundAction(action: () -> Unit) {
        foregroundActions.remove(action)
    }

    fun removeBackgroundAction(action: () -> Unit) {
        backgroundActions.remove(action)
    }

    fun onActivityStarted() {
        mainHandler.removeCallbacks(backgroundRunnable)
        val actions = synchronized(this) {
            started++
            if (started != 1) {
                emptyList()
            } else {
                foregroundActions.toList()
            }
        }
        actions.forEach { runCatching { it() } }
    }

    fun onActivityStopped() {
        val enteredBackground = synchronized(this) {
            if (started == 0) {
                false
            } else {
                started--
                started == 0
            }
        }
        if (enteredBackground) {
            mainHandler.removeCallbacks(backgroundRunnable)
            mainHandler.postDelayed(backgroundRunnable, BACKGROUND_DEBOUNCE_MS)
        }
    }

    private companion object {
        const val BACKGROUND_DEBOUNCE_MS = 300L
    }
}

val appLifecycle = AppLifecycle()
