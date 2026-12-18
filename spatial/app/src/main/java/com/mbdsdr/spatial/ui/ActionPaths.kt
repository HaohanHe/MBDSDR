package com.mbdsdr.spatial.ui

/**
 * 关键动作（规范 §8.3 / §8.6 的清单口径）。
 *
 * 枚举顺序即 `ActionPaths.violations()` 的输出顺序，也是 HUD/文档里的展示顺序；
 * 新增动作必须同时在 [ActionPaths.table] 里登记入口，否则表驱动测试直接判红。
 */
enum class KeyAction(val labelZh: String) {
    START_RECEIVE("开始接收"),
    STOP_RECEIVE("停止接收"),
    FLIP_TAROT("翻开星象牌"),
    AIM_TARGET("对准目标"),
    EXIT_IMMERSIVE("退出沉浸"),
    OPEN_WORKBENCH("打开工作台"),
}

/** 一条输入路径。语音不在范围内（见规范 §8.6），所以不设枚举值。 */
enum class InputPath(val labelZh: String) {
    GESTURE("手势"),
    HUD("HUD 按钮"),
    /** 头显里的独立 WindowContainer（如「只听 SDR」频谱窗口），与相机 HUD 是两个表面。 */
    WINDOW("头显独立窗口"),
    PHONE("手机遥控"),
    SYSTEM("系统返回/手柄"),
}

/**
 * 关键动作 → 冗余入口表的唯一事实源（判据 23）。
 *
 * 规则来自规范 §8.3「手势 ≠ 唯一路径」与 §8.6「冗余设计」：每个关键动作至少
 * 两条入口，且带手势的动作必须还有一条非手势入口（手势不能是唯一出口）。
 * 判定口径只在本文件实现，测试与后续界面提示都走这里，不另写一份。
 */
object ActionPaths {

    /** 一个动作至少要有的入口条数。 */
    private const val MIN_PATHS = 2

    /**
     * 登记表。只登记**已经接线**的入口；手势表以规范 §8.3 为准：
     * 捏合=确认/翻牌、张开手掌=开关工作台、指向=对准。
     *
     * 起停接收没有手势语义（规范未定义），第二入口是头显独立 SDR 窗口
     * （`SdrPanel` 在「只听 SDR」窗口里同样有开始/停止），不是手势。
     */
    val table: Map<KeyAction, Set<InputPath>> = mapOf(
        // HUD「开始接收」/ 独立 SDR 窗口的开始按钮
        KeyAction.START_RECEIVE to setOf(InputPath.HUD, InputPath.WINDOW),
        // HUD「停止接收」/ 独立 SDR 窗口的停止按钮
        KeyAction.STOP_RECEIVE to setOf(InputPath.HUD, InputPath.WINDOW),
        // 捏合翻牌 / HUD「翻开星象牌」
        KeyAction.FLIP_TAROT to setOf(InputPath.GESTURE, InputPath.HUD),
        // 指向停留 / HUD「对准目标」 / 工作台「今晚」行的「对准」按钮
        // （手机遥控的对准另走 net 层协议，不在此表）
        KeyAction.AIM_TARGET to setOf(
            InputPath.GESTURE, InputPath.HUD, InputPath.WINDOW),
        // 退出沉浸没有手势语义，靠 HUD 与系统返回/手柄
        KeyAction.EXIT_IMMERSIVE to setOf(InputPath.HUD, InputPath.SYSTEM),
        // 张开手掌开关工作台 / HUD「工作台」
        KeyAction.OPEN_WORKBENCH to setOf(InputPath.GESTURE, InputPath.HUD),
    )

    /** 某个动作登记的入口集合；表里没登记就是空集，不靠猜补默认值。 */
    fun paths(action: KeyAction): Set<InputPath> = table[action].orEmpty()

    /** 距「至少两条入口」还差几条；已达标（含超额）一律 0，不返回负数。 */
    fun missingFor(action: KeyAction): Int = (MIN_PATHS - paths(action).size).coerceAtLeast(0)

    /** 当前登记表的违规动作，顺序跟随 [KeyAction] 声明顺序。 */
    fun violations(): List<KeyAction> = violationsOf(table)

    /** 所有带手势入口的动作（用于「手势可用性」提示与降级开关）。 */
    fun gestureActions(): Set<KeyAction> =
        KeyAction.values().filter { table[it].orEmpty().contains(InputPath.GESTURE) }.toSet()

    /**
     * 纯判定函数：入口数 < 2，或含手势但没有任何非手势入口 → 违规。
     *
     * 表里缺项按「零入口」算违规，漏登记不会被当成没要求。返回顺序固定为
     * [KeyAction] 声明顺序，方便测试逐条钉住。
     */
    fun violationsOf(table: Map<KeyAction, Set<InputPath>>): List<KeyAction> =
        KeyAction.values().filter { action ->
            val registered = table[action].orEmpty()
            val tooFew = registered.size < MIN_PATHS
            val gestureOnly = registered.contains(InputPath.GESTURE) &&
                registered.all { it == InputPath.GESTURE }
            tooFew || gestureOnly
        }
}
