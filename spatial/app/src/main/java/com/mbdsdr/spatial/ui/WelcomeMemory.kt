package com.mbdsdr.spatial.ui

import android.content.Context
import android.content.SharedPreferences
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue

/**
 * 首启欢迎的显示口径（纯函数，JVM 单测覆盖）：
 * 只有「未读过 && 非演示运行中 && 用户主动打开工作台」三者同时成立才显示，
 * 演示剧本期间完全抑制，不挡星空、不自动开窗。
 */
object WelcomePolicy {
    fun shouldShowWelcome(
        seen: Boolean,
        demoRunning: Boolean,
        workbenchOpenedByUser: Boolean,
    ): Boolean = !seen && !demoRunning && workbenchOpenedByUser
}

/** 跨窗口（Stage / 工作台 WindowContainer）共享的会话标志。 */
object SessionFlags {
    /** 演示剧本是否在跑；离开沉浸界面时复位。 */
    var demoRunning by mutableStateOf(false)
}

/**
 * 首启欢迎与手势提示的记忆（X3）：读过的欢迎卡与手势提示落私有 prefs，
 * 重启不再自动出现；HUD「帮助」入口仍可随时重看。仿 [LayoutMemory] 的存法。
 */
object WelcomeMemory {
    private const val PREFS = "welcome"
    private const val KEY_WELCOME = "welcome_seen"
    private const val KEY_GESTURE = "gesture_hint_seen"

    var welcomeSeen by mutableStateOf(false)
        private set
    var gestureHintSeen by mutableStateOf(false)
        private set
    private var prefs: SharedPreferences? = null

    /** Application.onCreate 调一次；重复调用无副作用。 */
    fun init(context: Context) {
        if (prefs != null) return
        val p = context.applicationContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        prefs = p
        welcomeSeen = p.getBoolean(KEY_WELCOME, false)
        gestureHintSeen = p.getBoolean(KEY_GESTURE, false)
    }

    fun markWelcomeSeen() {
        if (welcomeSeen) return
        welcomeSeen = true
        prefs?.edit()?.putBoolean(KEY_WELCOME, true)?.apply()
    }

    fun markGestureHintSeen() {
        if (gestureHintSeen) return
        gestureHintSeen = true
        prefs?.edit()?.putBoolean(KEY_GESTURE, true)?.apply()
    }

    /** 测试复位（不落盘）。 */
    internal fun resetForTests(welcome: Boolean = false, gesture: Boolean = false) {
        welcomeSeen = welcome
        gestureHintSeen = gesture
        prefs = null
    }
}
