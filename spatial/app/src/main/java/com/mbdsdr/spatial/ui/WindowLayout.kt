package com.mbdsdr.spatial.ui

import com.pico.spatial.ui.foundation.dsl.ContainerProxy
import com.pico.spatial.ui.foundation.dsl.Placement

/** 子窗口相对锚点窗口的默认方位，对应 `Placement.left/right/bottom`。 */
enum class LayoutSide { LEFT, RIGHT, BELOW }

/** 一个空间窗口的默认布局定义（尺寸单位 dp）。 */
data class WindowSpec(
    val id: String,
    val tag: String,
    val widthDp: Int,
    val heightDp: Int,
    val side: LayoutSide,
    val anchorId: String,
)

enum class LayoutOpKind { CLOSE, OPEN }

/** 复位时的一步：先关掉旧窗口，再按默认 `placement` 重新打开。 */
data class LayoutOp(val kind: LayoutOpKind, val spec: WindowSpec)

/**
 * 四窗默认布局的唯一真源。
 *
 * `Main.kt` 的 `WindowContainer` 尺寸与 `placement` 全部从这里取，避免注册参数
 * 和复位计划各写一份。复位只关闭并重开三个伴随窗口，不碰主窗口，也不动
 * `ObservationState` 里的观测包/选中星——数据状态不由布局动作改写。
 *
 * 诚实边界：`SpatialNavigator` 没有「设置窗口位置」的 API，复位靠关闭后按注册的
 * `placement` 重新打开实现；设备上的实际落位未验证（本机无可用模拟器/真机）。
 */
object WindowLayout {
    const val SKY_ID = "Default"
    const val TASK_ID = "task"

    /**
     * 工作台窗口：由主 Stage 按需打开。
     *
     * 启动入口是 Stage 之后，SDK 不再把 LaunchActivity 当作 Main Activity
     * （Manifest 的 MAIN 是 Stage alias），"Default" 容器不会被注册，
     * 直接 startActivity(LaunchActivity) 会抛 WindowContainer(Default) not registered。
     * 因此工作台改成在 DSL 里注册的普通 WindowContainer，用 navigator 打开。
     */
    val WORKBENCH_SPEC = WindowSpec(
        id = "workbench",
        tag = "mbdsdr-workbench",
        // 它是星空旁边的控制台，不是第二张全屏星图。
        // 高 600：PICO 真机截图（2026-12-18）显示 500dp 时「射电」页底部
        // 收听/解调一行被窗口下沿裁掉；加高后不用滚动也能看到主要控件。
        widthDp = 820,
        heightDp = 600,
        // 意图是「工作台偏左、右侧留给望远镜」。
        // 实测 6.2.8 的 Stage 相对 placement 不生效：窗口仍落在视野中央，
        // 望远镜会被 960 dp 窗口压住一半。此值先表达意图，真机若支持左落位即可用。
        side = LayoutSide.LEFT,
        anchorId = "immersive-sky",
    )

    const val SKY_MIN_WIDTH_DP = 960
    const val SKY_MIN_HEIGHT_DP = 560

    val companions: List<WindowSpec> = listOf(
        WindowSpec(
            id = "spectrum",
            tag = "mbdsdr-spectrum",
            // 小窗：星空是主角，SDR 只占手边一块。
            widthDp = 560,
            heightDp = 300,
            side = LayoutSide.RIGHT,
            anchorId = SKY_ID,
        ),
        WindowSpec(
            id = "archive",
            tag = "mbdsdr-archive",
            widthDp = 620,
            heightDp = 420,
            side = LayoutSide.BELOW,
            anchorId = SKY_ID,
        ),
        WindowSpec(
            id = "station",
            tag = "mbdsdr-station",
            widthDp = 520,
            heightDp = 320,
            side = LayoutSide.BELOW,
            anchorId = "archive",
        ),
        // 任务窗口：与工作台、Full Space 并存；固定 tag 保证重复打开只复用不新建。
        WindowSpec(
            id = TASK_ID,
            tag = "mbdsdr-task",
            widthDp = 560,
            heightDp = 620,
            side = LayoutSide.RIGHT,
            anchorId = "archive",
        ),
    )

    fun companion(id: String): WindowSpec? = companions.firstOrNull { it.id == id }

    /**
     * 回到观测首页：只关闭伴随窗口，不自动重新铺满整圈面板。
     * 需要频谱、档案或任务时由用户显式打开；工作台另有独立入口，不在此列。
     */
    fun resetPlan(): List<LayoutOp> =
        companions.map { LayoutOp(LayoutOpKind.CLOSE, it) }

    /** `WindowContainer` 的 `placement` 块；找不到锚点时回退 `Placement.none()`。 */
    fun placementFor(
        spec: WindowSpec,
        containers: List<ContainerProxy>,
        preferredSide: LayoutSide? = null,
    ): Placement {
        val anchor = containers.firstOrNull { it.id == spec.anchorId }
            // Stage-only 时没有 Default 主窗，退到 Stage 容器本身，避免 placement 悬空。
            ?: containers.firstOrNull { it.id == "immersive-sky" }
            ?: return Placement.none()
        // U4：用户在「工作台 · 系统」里改过方位才用偏好；缺省仍是 spec.side（冻结默认）。
        val side = preferredSide ?: spec.side
        return when (side) {
            LayoutSide.LEFT -> Placement.left(anchor)
            LayoutSide.RIGHT -> Placement.right(anchor)
            LayoutSide.BELOW -> Placement.bottom(anchor)
        }
    }
}
