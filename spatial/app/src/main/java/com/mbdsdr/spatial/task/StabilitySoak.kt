package com.mbdsdr.spatial.task

import java.util.Locale

/** 资源探针：JVM 用 Runtime，真机再加 Debug / /proc/self/fd。 */
interface ResourceProbe {
    fun heapBytes(): Long

    /** 句柄数；平台取不到返回 null（如实「缺测」，不写 0）。 */
    fun fileDescriptors(): Int?
}

/** 只测 JVM 堆的探针（单测默认）。 */
class JvmHeapProbe : ResourceProbe {
    override fun heapBytes(): Long {
        val runtime = Runtime.getRuntime()
        return runtime.totalMemory() - runtime.freeMemory()
    }

    override fun fileDescriptors(): Int? = null
}

data class ResourceSample(
    val cycle: Int,
    val heapBytes: Long,
    val fileDescriptors: Int?,
)

data class SoakReport(
    val cycles: Int,
    val elapsedMs: Long,
    val samples: List<ResourceSample>,
    val failures: List<String>,
    val stateLeaks: List<String>,
) {
    val heapStart: Long get() = samples.firstOrNull()?.heapBytes ?: 0L
    val heapEnd: Long get() = samples.lastOrNull()?.heapBytes ?: 0L
    val heapGrowthBytes: Long get() = heapEnd - heapStart
    val heapPeakBytes: Long get() = samples.maxOfOrNull { it.heapBytes } ?: 0L
    val fdStart: Int? get() = samples.firstOrNull()?.fileDescriptors
    val fdEnd: Int? get() = samples.lastOrNull()?.fileDescriptors
    val fdGrowth: Int? get() = if (fdStart != null && fdEnd != null) fdEnd!! - fdStart!! else null

    /**
     * 结论：没有执行异常、没有状态泄漏，且句柄增长不超阈值（缺测不算通过也不算失败）。
     * 堆增长只报告不判定——JVM/Android 的 GC 时机不可控，拿单次堆差当泄漏会撒谎。
     */
    fun verdict(maxFdGrowth: Int = 8): SoakVerdict {
        if (failures.isNotEmpty() || stateLeaks.isNotEmpty()) return SoakVerdict.FAIL
        val fd = fdGrowth
        if (fd != null && fd > maxFdGrowth) return SoakVerdict.FAIL
        return SoakVerdict.PASS
    }

    fun summary(): String {
        val fdText = when {
            fdStart == null || fdEnd == null -> "句柄缺测（JVM 无 /proc/self/fd）"
            else -> "句柄 $fdStart → $fdEnd（${signed(fdGrowth ?: 0)}）"
        }
        return "循环 $cycles 次 · ${elapsedMs} ms · 堆 ${mib(heapStart)} → ${mib(heapEnd)}" +
            "（峰值 ${mib(heapPeakBytes)}）· $fdText · " +
            "异常 ${failures.size} · 状态泄漏 ${stateLeaks.size} · 结论 ${verdict()}"
    }

    private fun mib(bytes: Long): String = String.format(Locale.US, "%.1f MiB", bytes / 1048576.0)

    private fun signed(value: Int): String = if (value >= 0) "+$value" else value.toString()
}

enum class SoakVerdict { PASS, FAIL }

/** 30 分钟等效循环的计划：真跑按墙钟；CI 里按「循环数等效」压缩。 */
data class SoakPlan(
    val wallClockSeconds: Int = 30 * 60,
    /** 一次等效循环在 CI 里大约代表的墙钟毫秒数。 */
    val cycleWallMs: Int = 1_000,
) {
    val equivalentCycles: Int get() = (wallClockSeconds * 1000) / cycleWallMs.coerceAtLeast(1)
}

/**
 * 30 分钟稳定性自检的可跑框架（分层）。
 *
 * JVM 层（本类 + 单测）能验：窗口开关复用、跨窗口状态保留、模型/纹理引用释放、
 * 播放启停门闩、资源采样与判定逻辑。真机层（见 [DEVICE_ONLY]）才能验：
 * 真实 GL 纹理/Entity 的 native 内存、Activity/WindowContainer 生命周期、
 * MediaPlayer 句柄、系统级 fd、帧率与 ANR。
 */
class SoakHarness(
    private val probe: ResourceProbe,
    private val clock: () -> Long = { System.currentTimeMillis() },
) {
    fun run(
        cycles: Int,
        sampleEvery: Int = 1,
        leakCheck: () -> List<String> = { emptyList() },
        cycleAction: (Int) -> Unit,
    ): SoakReport {
        val failures = ArrayList<String>()
        val samples = ArrayList<ResourceSample>()
        val start = clock()
        for (cycle in 0 until cycles) {
            try {
                cycleAction(cycle)
            } catch (e: Throwable) {
                failures.add("第 $cycle 次循环异常：${e.javaClass.simpleName}: ${e.message}")
            }
            if (cycle % sampleEvery.coerceAtLeast(1) == 0 || cycle == cycles - 1) {
                samples.add(ResourceSample(cycle, probe.heapBytes(), probe.fileDescriptors()))
            }
        }
        return SoakReport(
            cycles = cycles,
            elapsedMs = clock() - start,
            samples = samples,
            failures = failures,
            stateLeaks = leakCheck(),
        )
    }

    companion object {
        /** 能在 JVM 单测里跑的部分。 */
        val JVM_TESTABLE = listOf(
            "窗口打开/复用/关闭序列（同一 id+tag 复用到前台，不重复新建）",
            "跨窗口进程级状态在关窗/重开后仍在",
            "模型/纹理句柄的 acquire/release 引用计数归零",
            "播放 start/stop 门闩：不重叠、最终回到 IDLE",
            "资源采样与判定逻辑（堆只报告、句柄/泄漏才判定）",
        )

        /** 必须真机（PICO）才能验证的部分。 */
        val DEVICE_ONLY = listOf(
            "SpatialView / Entity.load 真实 GL 纹理与 native 堆增长（Debug.getNativeHeapAllocatedSize）",
            "WindowContainer / Stage 的真实生命周期与前后台切换",
            "MediaPlayer / AudioTrack 的句柄与音频焦点释放",
            "系统 fd 数与 /proc/self/fd（Android 上用 ParcelFileDescriptor 或 /proc 统计）",
            "30 分钟真实墙钟运行、帧率掉帧与 ANR 监控",
            "SDR/gateway 网络断连重连下的会话清理",
        )
    }
}

/**
 * 窗口开关的纯模型：对应 SDK 的 `openWindowContainer(id, tag)` 复用语义。
 * 同 id + 同 tag 再次打开只把窗口调回前台（reuse），不是新建。
 */
class WindowSoakModel(private val ids: List<String>) {
    private val open = LinkedHashSet<String>()
    private val retainedState = HashMap<String, String>()

    var realOpens = 0
        private set
    var reuseOpens = 0
        private set
    var stateLosses = 0
        private set

    fun open(id: String, tag: String) {
        require(tag.isNotBlank()) { "复用打开必须带 tag，否则每次都是新建" }
        if (open.add(id)) realOpens++ else reuseOpens++
        if (!retainedState.containsKey(id)) retainedState[id] = "state-$id"
    }

    fun close(id: String) {
        open.remove(id)
    }

    fun focus(id: String) {
        if (id in open) {
            open.remove(id)
            open.add(id)
        }
    }

    /** 关窗再开窗后检查状态还在；丢失计入 stateLosses。 */
    fun verifyState(id: String, expected: String) {
        if (retainedState[id] != expected) stateLosses++
    }

    fun openCount(): Int = open.size

    fun currentlyOpen(): List<String> = open.toList()

    fun stateOf(id: String): String? = retainedState[id]
}

/**
 * 模型/纹理加载-释放的纯模型：只记录引用，不碰真实 GL。
 * 真机版本应把 [acquire] 换成 Entity.load / Texture 创建，[release] 换成释放。
 */
class AssetRefModel {
    private val live = HashMap<String, Int>()
    var acquires = 0
        private set
    var releases = 0
        private set

    fun acquire(key: String) {
        live[key] = (live[key] ?: 0) + 1
        acquires++
    }

    fun release(key: String) {
        val count = live[key] ?: 0
        if (count <= 0) return
        if (count == 1) live.remove(key) else live[key] = count - 1
        releases++
    }

    fun liveKeys(): Set<String> = live.keys.toSet()
    fun liveTotal(): Int = live.values.sum()
}

/** 播放启停门闩的纯模型：不允许重叠会话，停止后必须回到 IDLE。 */
class PlaybackSoakModel {
    enum class State { IDLE, RUNNING, STOPPING }

    var state: State = State.IDLE
        private set
    var rejections = 0
        private set
    var leakedSessions = 0
        private set
    private var session: Int? = null
    private var nextId = 1

    fun start(): Boolean {
        if (state != State.IDLE) {
            rejections++
            return false
        }
        session = nextId++
        state = State.RUNNING
        return true
    }

    fun stop(): Boolean {
        if (state != State.RUNNING) {
            rejections++
            return false
        }
        state = State.STOPPING
        return true
    }

    fun finishStop() {
        if (state != State.STOPPING) return
        session = null
        state = State.IDLE
    }

    fun leaked(): Boolean = state == State.IDLE && session != null
}

/**
 * 把三类反复操作（切窗口 / 加载释放模型与纹理 / 开始停止播放）压进一个
 * 30 分钟等效循环。纯模型层，可在 JVM 单测和头显上同跑；真机专属项见
 * [SoakHarness.DEVICE_ONLY]，不能拿这份报告冒充真机 soak。
 */
object StabilitySoakRunner {
    fun runEquivalent30Min(
        probe: ResourceProbe = JvmHeapProbe(),
        cycleWallMs: Int = 1_000,
    ): SoakReport {
        val plan = SoakPlan(wallClockSeconds = 30 * 60, cycleWallMs = cycleWallMs)
        val cycles = plan.equivalentCycles.coerceAtLeast(1)
        val windows = WindowSoakModel(listOf("sky", "task", "spectrum", "archive"))
        val assets = AssetRefModel()
        val playback = PlaybackSoakModel()
        return SoakHarness(probe).run(
            cycles = cycles,
            sampleEvery = (cycles / 60).coerceAtLeast(1),
            leakCheck = {
                buildList {
                    if (windows.stateLosses > 0) {
                        add("关窗重开后任务状态丢失 ${windows.stateLosses} 次")
                    }
                    if (assets.liveTotal() != 0) {
                        add("模型/纹理引用未释放：剩余 ${assets.liveTotal()} 个")
                    }
                    if (playback.state != PlaybackSoakModel.State.IDLE) {
                        add("播放未回到 IDLE：${playback.state}")
                    }
                    if (playback.leaked()) add("播放会话泄漏")
                }
            },
        ) { cycle ->
            // 反复切换窗口：开/聚焦/关/再开，状态必须还在。
            windows.open("sky", "mbdsdr-sky")
            windows.open("task", "mbdsdr-task")
            windows.focus("task")
            windows.focus("sky")
            windows.close("task")
            windows.open("task", "mbdsdr-task")
            windows.verifyState("task", "state-task")

            // 反复加载/释放模型与纹理：引用必须归零。
            assets.acquire("astronomical-telescope.glb")
            assets.release("astronomical-telescope.glb")
            assets.acquire("sky-texture")
            assets.release("sky-texture")

            // 反复开始/停止播放：不允许重叠，必须回到 IDLE。
            check(playback.start()) { "第 $cycle 次播放启动被拒" }
            check(playback.stop()) { "第 $cycle 次播放停止被拒" }
            playback.finishStop()
            check(playback.state == PlaybackSoakModel.State.IDLE) { "第 $cycle 次播放未回 IDLE" }
        }
    }
}
