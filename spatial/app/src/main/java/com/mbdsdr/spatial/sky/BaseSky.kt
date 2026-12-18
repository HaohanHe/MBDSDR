package com.mbdsdr.spatial.sky

import android.content.Context
import com.mbdsdr.spatial.data.Star
import org.json.JSONObject
import kotlin.math.asin
import kotlin.math.atan2
import kotlin.math.cos
import kotlin.math.sin
import kotlin.math.tan

/**
 * 内置真实星表底图（HYG v4.1 · V≤6.0 · CC BY-SA 4.0）。
 *
 * 诚实口径：底图是**真实星表**，不是示意星；但只含 J2000 赤道坐标，
 * 地平坐标由本文件按标准 GMST/时角公式现算，**未含岁差、自行、大气折射**
 * （观测包 bundle 才带完整口径）。UI 必须把这句口径显示出来。
 * 站址缺省用中性示例值 (0,0)，不写真实地理位置默认值（AGENTS §1）。
 */
object BaseSky {
    @Volatile
    private var loaded = false
    @Volatile
    private var loadFailureText: String? = null
    /** 供 UI 在后台解析完成后切到 ready；解析前为 false。 */
    val isLoaded: Boolean get() = loaded
    /**
     * 星表解析失败原因；null = 未失败（加载中或已就绪）。
     *
     * UI 必须把它显示出来：解析失败时不能继续显示「解析中…」，更不能把
     * 空星表当成已就绪的天空。
     */
    val loadFailure: String? get() = loadFailureText
    private var ra = DoubleArray(0)
    private var dec = DoubleArray(0)
    private var mag = DoubleArray(0)
    private var names = arrayOfNulls<String>(0)
    var namedZh: Map<String, String> = emptyMap()
        private set
    var lines: List<Pair<String, String>> = emptyList()
        private set
    private var namedRaDec: Map<String, Pair<Double, Double>> = emptyMap()

    /** 指星即答：真实星表自带的中文名/距离/光谱/注记与星座中文名。 */
    data class NamedInfo(
        val zh: String?,
        val ly: Double?,
        val sp: String?,
        val note: String?,
        val mag: Double?,
    )
    var namedInfo: Map<String, NamedInfo> = emptyMap()
        private set
    var constellationZh: Map<String, String> = emptyMap()
        private set
    var starConstellation: Map<String, String> = emptyMap()
        private set

    private var cacheKey: Long = Long.MIN_VALUE
    private var cacheLat = Double.NaN
    private var cacheLon = Double.NaN
    private var cache: List<Star> = emptyList()

    fun load(context: Context) {
        if (loaded) return
        synchronized(this) {
        if (loaded) return
        try {
            val text = context.assets.open("sky_base.json").bufferedReader().use { it.readText() }
            val root = JSONObject(text)
            val arr = root.getJSONArray("stars")
            val n = arr.length()
            ra = DoubleArray(n); dec = DoubleArray(n); mag = DoubleArray(n)
            names = arrayOfNulls(n)
            for (i in 0 until n) {
                val s = arr.getJSONArray(i)
                ra[i] = s.getDouble(0) / 1000.0
                dec[i] = s.getDouble(1) / 1000.0
                mag[i] = s.getDouble(2) / 100.0
            }
            val namedArr = root.getJSONArray("named")
            val zh = HashMap<String, String>()
            val rd = HashMap<String, Pair<Double, Double>>()
            val info = HashMap<String, NamedInfo>()
            for (i in 0 until namedArr.length()) {
                val o = namedArr.getJSONObject(i)
                val nm = o.getString("n")
                rd[nm] = o.getDouble("ra") to o.getDouble("dec")
                val z = o.optString("zh", "")
                if (z.isNotEmpty()) zh[nm] = z
                info[nm] = NamedInfo(
                    zh = z.ifEmpty { null },
                    ly = if (o.isNull("ly")) null else o.optDouble("ly", Double.NaN).takeIf { it.isFinite() },
                    sp = o.optString("sp", "").ifEmpty { null },
                    note = o.optString("note", "").ifEmpty { null },
                    mag = if (o.isNull("m")) null else o.optDouble("m", Double.NaN).takeIf { it.isFinite() },
                )
                // 底图星点挂上拉丁名，供连线与标签匹配
                val r = o.getDouble("ra"); val d = o.getDouble("dec")
                for (k in ra.indices) {
                    if (kotlin.math.abs(ra[k] - r) < 0.02 && kotlin.math.abs(dec[k] - d) < 0.02) {
                        names[k] = nm
                        break
                    }
                }
            }
            namedZh = zh
            namedRaDec = rd
            namedInfo = info
            val conObj = root.optJSONObject("constellations")
            val cz = HashMap<String, String>()
            val sc = HashMap<String, String>()
            if (conObj != null) {
                for (key in conObj.keys()) {
                    val o = conObj.getJSONObject(key)
                    cz[key] = o.optString("zh", key)
                }
            }
            val linesObj = root.getJSONObject("lines")
            val ls = ArrayList<Pair<String, String>>()
            for (key in linesObj.keys()) {
                val seg = linesObj.getJSONArray(key)
                for (i in 0 until seg.length()) {
                    val p = seg.getJSONArray(i)
                    val a = p.getString(0); val b = p.getString(1)
                    ls.add(a to b)
                    sc[a] = key; sc[b] = key
                }
            }
            lines = ls
            constellationZh = cz
            starConstellation = sc
            // 只有成功才发布 ready；失败由 catch 记原因，UI 显示「加载失败」。
            loaded = true
            loadFailureText = null
        } catch (e: Exception) {
            // 旧实现用 runCatching 吞掉异常后照样置 loaded=true，UI 会显示
            // 一片「已就绪」但没有底图星的天空（2026-12-11 审查发现）。
            // 不吞 Error（OOM/链接错误该崩就崩），只把可解析失败留痕。
            loaded = false
            loadFailureText = "${e.javaClass.simpleName}: ${e.message ?: "无详情"}"
        }
        }
    }

    /** 格林尼治恒星时（度）；与 altAz 共用同一公式，供 HUD 显示与测试。 */
    fun gmstDeg(unixSec: Long): Double {
        val jd = unixSec / 86400.0 + 2440587.5
        val d = jd - 2451545.0
        val gmst = 280.46061837 + 360.98564736629 * d
        return ((gmst % 360.0) + 360.0) % 360.0
    }

    /** 当地恒星时（度）= GMST + 东经；HUD 以小时显示。 */
    fun lstDeg(unixSec: Long, lonDeg: Double): Double =
        ((gmstDeg(unixSec) + lonDeg) % 360.0 + 360.0) % 360.0

    /** J2000 赤道 → 地平（标准时角法；无岁差/自行/折射，口径见类注释）。 */
    fun altAz(raDeg: Double, decDeg: Double, latDeg: Double, lonDeg: Double, unixSec: Long): Pair<Double, Double> {
        val lst = lstDeg(unixSec, lonDeg)
        val h = Math.toRadians(lst - raDeg)
        val lat = Math.toRadians(latDeg)
        val dec = Math.toRadians(decDeg)
        val sinAlt = sin(dec) * sin(lat) + cos(dec) * cos(lat) * cos(h)
        val alt = asin(sinAlt.coerceIn(-1.0, 1.0))
        val azS = atan2(sin(h), cos(h) * sin(lat) - tan(dec) * cos(lat))
        val az = ((Math.toDegrees(azS) + 180.0) % 360.0 + 360.0) % 360.0
        return Math.toDegrees(alt) to az
    }

    /** 每分钟桶缓存一次；5071 颗的三角运算不逐帧重算。 */
    fun starsFor(unixSec: Long, latDeg: Double, lonDeg: Double): List<Star> {
        val bucket = unixSec / 60
        if (bucket == cacheKey && latDeg == cacheLat && lonDeg == cacheLon) return cache
        val out = ArrayList<Star>(ra.size)
        for (i in ra.indices) {
            val (alt, az) = altAz(ra[i], dec[i], latDeg, lonDeg, unixSec)
            if (alt < 0.0) continue
            out.add(
                Star(
                    name = names[i],
                    raDeg = ra[i],
                    decDeg = dec[i],
                    mag = mag[i],
                    altDeg = alt,
                    azDeg = az,
                    visible = true,
                )
            )
        }
        cacheKey = bucket; cacheLat = latDeg; cacheLon = lonDeg; cache = out
        return out
    }

    fun namedAltAz(name: String, latDeg: Double, lonDeg: Double, unixSec: Long): Pair<Double, Double>? {
        val rd = namedRaDec[name] ?: return null
        return altAz(rd.first, rd.second, latDeg, lonDeg, unixSec)
    }

    /** 瞄准方向（赤道坐标）角距最近的命名星；超过 maxDeg 返回 null（不硬凑）。 */
    fun nearestNamed(raDeg: Double, decDeg: Double, maxDeg: Double): String? {
        var best: String? = null
        var bestSep = maxDeg
        val r = Math.toRadians(raDeg); val d = Math.toRadians(decDeg)
        for ((nm, rd) in namedRaDec) {
            val r2 = Math.toRadians(rd.first); val d2 = Math.toRadians(rd.second)
            val cosSep = sin(d) * sin(d2) + cos(d) * cos(d2) * cos(r - r2)
            val sep = Math.toDegrees(kotlin.math.acos(cosSep.coerceIn(-1.0, 1.0)))
            if (sep < bestSep) { bestSep = sep; best = nm }
        }
        return best
    }
}