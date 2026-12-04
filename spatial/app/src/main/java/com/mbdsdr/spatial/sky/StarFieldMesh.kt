package com.mbdsdr.spatial.sky

import android.content.Context
import android.graphics.Bitmap
import android.util.Log
import com.pico.spatial.core.ecs.BoundingBox
import com.pico.spatial.core.ecs.resource.MeshIndexSizeType
import com.pico.spatial.core.ecs.resource.MeshResource
import com.pico.spatial.core.ecs.resource.MeshVertexAttribute
import com.pico.spatial.core.ecs.resource.MeshVertexAttributeType
import com.pico.spatial.core.ecs.resource.PrimitiveType
import com.pico.spatial.core.ecs.resource.RawMesh
import com.pico.spatial.core.ecs.resource.RawMeshDescriptorBuilder
import com.pico.spatial.core.ecs.resource.RawMeshStreamAttribute
import com.pico.spatial.core.ecs.resource.RawMeshStreamLayout
import com.pico.spatial.core.ecs.resource.TextureCreateOption
import com.pico.spatial.core.ecs.resource.TextureMipmapMode
import com.pico.spatial.core.ecs.resource.TextureResource
import com.pico.spatial.core.math.Vector3
import org.json.JSONObject
import kotlin.math.abs
import kotlin.math.cos
import kotlin.math.exp
import kotlin.math.sin
import kotlin.math.tan

/**
 * 星点与银河的几何化渲染。
 *
 * 为什么不用天球贴图：6.2.8 的 `createSphere` 是 LEGACY 经纬球，UV 极点落在
 * `+Y`（赤道面 RA90/270），等距柱状星图贴上去会被横向拉成一道道短划线。
 * 这里把每颗星做成一块**切于天球、正对用户**的小四边形，用加色混合的软光点
 * 贴图显示：星点是圆的，不随球体 UV 变形，也不受极点影响。
 *
 * 坐标：网格建在 J2000 赤道系（X=RA0，Y=RA90，Z=北天极），整体由
 * [SkySphereHolder.setRotation] 用现算的四元数转到当前地平坐标。
 */
object StarFieldMesh {
    private const val SKY_RADIUS = 45f
    private const val STAR_SPRITE = 64
    private const val MW_SPRITE = 128

    private class Quads(val count: Int) {
        val positions = FloatArray(count * 12)
        val uvs = FloatArray(count * 8)
        val colors = ByteArray(count * 16)
        val indices = ShortArray(count * 6)
        var cursor = 0

        fun add(dirX: Float, dirY: Float, dirZ: Float, radius: Float, r: Int, g: Int, b: Int) {
            if (cursor >= count) return
            val len = kotlin.math.sqrt(dirX * dirX + dirY * dirY + dirZ * dirZ)
            if (len < 1e-6f) return
            val dx = dirX / len
            val dy = dirY / len
            val dz = dirZ / len
            // 任选一条与视线不平行的参考轴，构造切平面的两个基向量。
            val ux = if (abs(dz) < 0.95f) 0f else 1f
            val uy = 0f
            val uz = if (abs(dz) < 0.95f) 1f else 0f
            var t1x = uy * dz - uz * dy
            var t1y = uz * dx - ux * dz
            var t1z = ux * dy - uy * dx
            val t1len = kotlin.math.sqrt(t1x * t1x + t1y * t1y + t1z * t1z)
            if (t1len < 1e-6f) return
            t1x /= t1len; t1y /= t1len; t1z /= t1len
            val t2x = dy * t1z - dz * t1y
            val t2y = dz * t1x - dx * t1z
            val t2z = dx * t1y - dy * t1x

            val cx = dx * SKY_RADIUS
            val cy = dy * SKY_RADIUS
            val cz = dz * SKY_RADIUS
            val v = cursor * 4
            val corners = floatArrayOf(
                -1f, -1f,
                1f, -1f,
                1f, 1f,
                -1f, 1f,
            )
            for (k in 0 until 4) {
                val sx = corners[k * 2] * radius
                val sy = corners[k * 2 + 1] * radius
                val p = (v + k) * 3
                positions[p] = cx + t1x * sx + t2x * sy
                positions[p + 1] = cy + t1y * sx + t2y * sy
                positions[p + 2] = cz + t1z * sx + t2z * sy
                val uv = (v + k) * 2
                uvs[uv] = corners[k * 2] * 0.5f + 0.5f
                uvs[uv + 1] = corners[k * 2 + 1] * 0.5f + 0.5f
                val c = (v + k) * 4
                colors[c] = r.toByte()
                colors[c + 1] = g.toByte()
                colors[c + 2] = b.toByte()
                colors[c + 3] = 255.toByte()
            }
            val i = cursor * 6
            indices[i] = v.toShort()
            indices[i + 1] = (v + 1).toShort()
            indices[i + 2] = (v + 2).toShort()
            indices[i + 3] = v.toShort()
            indices[i + 4] = (v + 2).toShort()
            indices[i + 5] = (v + 3).toShort()
            cursor++
        }
    }

    /** 一次星表读取得到的两层网格：星点 + 亮星光晕。 */
    class StarFieldMeshes(val stars: MeshResource?, val glow: MeshResource?)

    /**
     * 读 assets 星表，同时建星点与亮星光晕；优先 V≤6.5 深空表，失败退回内置底图。
     *
     * 合并成一次解析：星表是 1–2 MB 的 JSON，冷启动时分两次读会多一份解析开销
     * 和瞬时内存，而模拟器本来就在内存边缘。
     */
    fun buildStarField(context: Context): StarFieldMeshes? = runCatching {
        val text = runCatching {
            context.assets.open("sky/stars_deep.json").bufferedReader().use { it.readText() }
        }.getOrElse {
            context.assets.open("sky_base.json").bufferedReader().use { it.readText() }
        }
        val arr = JSONObject(text).getJSONArray("stars")
        // 先数一遍亮星，避免给光晕开一个几万长度的数组。
        var brightCount = 0
        for (i in 0 until arr.length()) {
            if (arr.getJSONArray(i).getDouble(2) / 100.0 <= 1.2) brightCount++
        }
        val stars = Quads(arr.length())
        val glow = Quads(brightCount)
        for (i in 0 until arr.length()) {
            val s = arr.getJSONArray(i)
            val ra = Math.toRadians(s.getDouble(0) / 1000.0)
            val dec = Math.toRadians(s.getDouble(1) / 1000.0)
            val mag = s.getDouble(2) / 100.0
            val bv = if (s.length() > 3) s.getDouble(3) / 100.0 else 0.6
            val cd = cos(dec)
            val dirX = (cd * cos(ra)).toFloat()
            val dirY = (cd * sin(ra)).toFloat()
            val dirZ = sin(dec).toFloat()
            // 星等 → 视觉大小与亮度：暗星也留一点点可见尺寸，亮星明显更大更亮。
            val t = ((7.0 - mag) / 8.2).coerceIn(0.0, 1.0)
            val radiusDeg = 0.070 + 0.150 * Math.pow(t, 1.35)
            val radius = (SKY_RADIUS * tan(Math.toRadians(radiusDeg))).toFloat()
            val lum = (0.30 + 0.70 * t * t).coerceIn(0.0, 1.0)
            val (cr, cg, cb) = starTint(bv)
            stars.add(
                dirX, dirY, dirZ, radius,
                (cr * lum * 255).toInt().coerceIn(0, 255),
                (cg * lum * 255).toInt().coerceIn(0, 255),
                (cb * lum * 255).toInt().coerceIn(0, 255),
            )
            // 亮星光晕：1.2 等以上约二十来颗，加一层很淡的大光斑。
            // 越亮的光斑越大：1.2 等约 1.2 m，0 等约 2 m（45 m 天球上 ≈1.5°–2.5°）。
            if (mag <= 1.2) {
                val gt = ((1.2 - mag) / 1.2).coerceIn(0.0, 1.0)
                // 0.9–1.45 m（45 m 天球上约 1.1°–1.8°）：再大就变成一团棉球。
                val gRadius = (0.90 + 0.55 * gt).toFloat()
                // 加色叠加很非线性：80 会糊成褐色球，55 才是一层柔光。
                val gain = 55f
                glow.add(
                    dirX, dirY, dirZ, gRadius,
                    (cr * gain).toInt().coerceIn(0, 255),
                    (cg * gain).toInt().coerceIn(0, 255),
                    (cb * gain).toInt().coerceIn(0, 255),
                )
            }
        }
        StarFieldMeshes(
            createMesh(stars, "starfield"),
            if (brightCount > 0) createMesh(glow, "bright_star_glow") else null,
        )
    }.onFailure { Log.e("MBDSDR-SKY", "星空网格创建失败", it) }.getOrNull()

    /**
     * 地平线薄雾：一圈切于天球的低亮度云斑，只抬亮地平线附近。
     *
     * 用星点同一条四边形管线，而不是大球体：
     * 6.2 模拟器会把包住相机的球网格整颗剔掉（实测完全不可见）。
     * 高度取 2°，云斑半径 9 m（约 ±11°），96 块互相重叠成一条连续的软带。
     */
    fun buildHorizonHaze(): MeshResource? = runCatching {
        val count = 120
        val quads = Quads(count)
        val alt = Math.toRadians(2.0)
        val ca = cos(alt)
        for (i in 0 until count) {
            val az = Math.toRadians(i * 360.0 / count)
            quads.add(
                (sin(az) * ca).toFloat(),
                sin(alt).toFloat(),
                (-cos(az) * ca).toFloat(),
                // 16 m 的云斑在 45 m 处约 ±20°，相邻叠得很密，
                // 亮度压到很低后才会是一条连续的软带，不出现“棉球串”。
                16f,
                // 加色叠加会被放大数倍：这里只给 5/6/10，
                // 最终画面是一条约 +20 的深蓝薄雾，而不是一堵发光的雾墙。
                5, 6, 10,
            )
        }
        createMesh(quads, "horizon_haze")
    }.onFailure { Log.e("MBDSDR-SKY", "地平线雾网格创建失败", it) }.getOrNull()

    /** 银河云团：大量低亮度、大尺寸的加色光斑叠成一条柔和的星河。 */
    fun buildMilkyWay(context: Context): MeshResource? = runCatching {
        val text = context.assets.open("sky/milkyway.json").bufferedReader().use { it.readText() }
        val arr = JSONObject(text).getJSONArray("puffs")
        val quads = Quads(arr.length())
        for (i in 0 until arr.length()) {
            val p = arr.getJSONArray(i)
            val ra = Math.toRadians(p.getDouble(0))
            val dec = Math.toRadians(p.getDouble(1))
            val radiusDeg = p.getDouble(2)
            val intensity = p.getDouble(3)
            val warm = p.getDouble(4)
            val cd = cos(dec)
            val radius = (SKY_RADIUS * tan(Math.toRadians(radiusDeg))).toFloat()
            // 加色叠加时上万个光斑会累积；单块亮度压低，只保留柔和层次。
            // 0.024 是模拟器实截后从 0.016 小幅上调：要在余光里看见星河，
            // 但不能变成一条盖住暗星的白雾。
            val lum = (0.024 * intensity).coerceIn(0.004, 0.055)
            val cr = 0.68 + 0.32 * warm
            val cg = 0.78 + 0.08 * warm
            val cb = 1.00 - 0.16 * warm
            quads.add(
                (cd * cos(ra)).toFloat(), (cd * sin(ra)).toFloat(), sin(dec).toFloat(), radius,
                (cr * lum * 255).toInt().coerceIn(0, 255),
                (cg * lum * 255).toInt().coerceIn(0, 255),
                (cb * lum * 255).toInt().coerceIn(0, 255),
            )
        }
        createMesh(quads, "milkyway")
    }.onFailure { Log.e("MBDSDR-SKY", "银河网格创建失败", it) }.getOrNull()

    /** 银河碎星：小尺寸高密度光点，让光带看起来是星，而不是一团灰雾。 */
    fun buildMilkyWayDust(context: Context): MeshResource? = runCatching {
        val text = context.assets.open("sky/milkyway_dust.json").bufferedReader().use { it.readText() }
        val arr = JSONObject(text).getJSONArray("stars")
        val quads = Quads(arr.length())
        for (i in 0 until arr.length()) {
            val p = arr.getJSONArray(i)
            val ra = Math.toRadians(p.getDouble(0))
            val dec = Math.toRadians(p.getDouble(1))
            val intensity = p.getDouble(2)
            val warm = p.getDouble(3)
            val cd = cos(dec)
            val radiusDeg = 0.040 + 0.050 * intensity
            val radius = (SKY_RADIUS * tan(Math.toRadians(radiusDeg))).toFloat()
            val lum = (0.22 + 0.55 * intensity).coerceIn(0.10, 0.8)
            val cr = 0.62 + 0.28 * warm
            val cg = 0.74 + 0.08 * warm
            val cb = 1.00 - 0.14 * warm
            quads.add(
                (cd * cos(ra)).toFloat(), (cd * sin(ra)).toFloat(), sin(dec).toFloat(), radius,
                (cr * lum * 255).toInt().coerceIn(0, 255),
                (cg * lum * 255).toInt().coerceIn(0, 255),
                (cb * lum * 255).toInt().coerceIn(0, 255),
            )
        }
        createMesh(quads, "milkyway_dust")
    }.onFailure { Log.e("MBDSDR-SKY", "银河碎星创建失败", it) }.getOrNull()

    /**
     * 真实银河全景球面（ESO/S. Brunier，银河坐标）。
     *
     * 不再用 `createSphere` 的 LEGACY UV（会把星点拉成短划线），而是按标准
     * 等距柱状 UV 自建 160×80 网格：u=银经、v=银纬，顶点直接换算到 J2000 赤道系，
     * 之后与星点共用同一个 [SkySphereHolder.setRotation] 四元数。
     */
    fun buildMilkyWayPanorama(): MeshResource? = runCatching {
        val lonSeg = 160
        val latSeg = 80
        val vertexCount = (lonSeg + 1) * (latSeg + 1)
        val indexCount = lonSeg * latSeg * 6
        val positions = FloatArray(vertexCount * 3)
        val uvs = FloatArray(vertexCount * 2)
        val indices = ShortArray(indexCount)

        // 银道系基向量在 J2000 赤道系中的方向：
        // z=北银极，x=银心（l=0,b=0），y=z×x（l=90）。
        val ngpRa = Math.toRadians(192.85948)
        val ngpDec = Math.toRadians(27.12825)
        val zx = (cos(ngpDec) * cos(ngpRa)).toFloat()
        val zy = (cos(ngpDec) * sin(ngpRa)).toFloat()
        val zz = sin(ngpDec).toFloat()
        val gcRa = Math.toRadians(266.40510)
        val gcDec = Math.toRadians(-28.936175)
        val xx = (cos(gcDec) * cos(gcRa)).toFloat()
        val xy = (cos(gcDec) * sin(gcRa)).toFloat()
        val xz = sin(gcDec).toFloat()
        var yx = zy * xz - zz * xy
        var yy = zz * xx - zx * xz
        var yz = zx * xy - zy * xx
        val yLen = kotlin.math.sqrt(yx * yx + yy * yy + yz * yz)
        yx /= yLen; yy /= yLen; yz /= yLen

        var v = 0
        for (i in 0..latSeg) {
            val b = Math.toRadians(90.0 - 180.0 * i / latSeg)
            val cb = cos(b).toFloat()
            val sb = sin(b).toFloat()
            for (j in 0..lonSeg) {
                // ESO 全景以银心为画面中心，所以几何上整体转 180°，
                // 让贴图中心 u=0.5 对准银心；这样 u 保持 0→1 单调，不在中间断缝。
                val l = Math.toRadians(360.0 * j / lonSeg + 180.0)
                val gx = cb * cos(l).toFloat()
                val gy = cb * sin(l).toFloat()
                val gz = sb
                // 银道 → J2000 赤道
                val ex = xx * gx + yx * gy + zx * gz
                val ey = xy * gx + yy * gy + zy * gz
                val ez = xz * gx + yz * gy + zz * gz
                positions[v * 3] = ex * SKY_RADIUS
                positions[v * 3 + 1] = ey * SKY_RADIUS
                positions[v * 3 + 2] = ez * SKY_RADIUS
                uvs[v * 2] = j.toFloat() / lonSeg
                uvs[v * 2 + 1] = i.toFloat() / latSeg
                v++
            }
        }
        var k = 0
        for (i in 0 until latSeg) {
            for (j in 0 until lonSeg) {
                val a = i * (lonSeg + 1) + j
                val b2 = a + 1
                val c = a + (lonSeg + 1)
                val d = c + 1
                indices[k++] = a.toShort()
                indices[k++] = b2.toShort()
                indices[k++] = c.toShort()
                indices[k++] = b2.toShort()
                indices[k++] = d.toShort()
                indices[k++] = c.toShort()
            }
        }

        val name = "milkyway_eso"
        val descriptor = RawMeshDescriptorBuilder().use { builder ->
            builder
                .streamLayout(RawMeshStreamLayout(bufferSlot = 0, baseOffset = 0, stride = 20))
                .streamAttribute(
                    RawMeshStreamAttribute(
                        attribute = MeshVertexAttribute.POSITION,
                        valueType = MeshVertexAttributeType.FLOAT3,
                        isNormalized = false,
                        recordByteOffset = 0,
                        streamLayoutIndex = 0,
                    ),
                )
                .streamAttribute(
                    RawMeshStreamAttribute(
                        attribute = MeshVertexAttribute.UV0,
                        valueType = MeshVertexAttributeType.FLOAT2,
                        isNormalized = false,
                        recordByteOffset = 12,
                        streamLayoutIndex = 0,
                    ),
                )
                .vertexCount(vertexCount)
                .indexCount(indexCount)
                .indexType(MeshIndexSizeType.UNSIGNED_SHORT)
                .isDynamic(false)
                .boundingBox(
                    BoundingBox(
                        center = Vector3(0f, 0f, 0f),
                        halfExtent = Vector3(SKY_RADIUS, SKY_RADIUS, SKY_RADIUS),
                    ),
                )
                .addSubMesh(0, indexCount, 0, name, PrimitiveType.TRIANGLES)
                .build()
        }
        descriptor.use { desc ->
            RawMesh.create(desc).use { raw ->
                check(raw.isValid()) { "$name RawMesh 无效" }
                check(raw.populateVertexBuffer(0) { buffer ->
                    var offset = 0
                    for (i in 0 until vertexCount) {
                        buffer.putFloat(offset, positions[i * 3])
                        buffer.putFloat(offset + 4, positions[i * 3 + 1])
                        buffer.putFloat(offset + 8, positions[i * 3 + 2])
                        buffer.putFloat(offset + 12, uvs[i * 2])
                        buffer.putFloat(offset + 16, uvs[i * 2 + 1])
                        offset += 20
                    }
                    true
                }) { "$name 顶点写入失败" }
                check(raw.populateIndicesBuffer { buffer ->
                    var offset = 0
                    for (i in 0 until indexCount) {
                        buffer.putShort(offset, indices[i])
                        offset += 2
                    }
                    true
                }) { "$name 索引写入失败" }
                MeshResource.createWithRawMesh(raw, name)
            }
        }
    }.onFailure { Log.e("MBDSDR-SKY", "ESO 银河全景创建失败", it) }.getOrNull()

    private fun createMesh(quads: Quads, name: String): MeshResource {
        val vertexCount = quads.count * 4
        val indexCount = quads.count * 6
        if (vertexCount > 65535) {
            Log.w("MBDSDR-SKY", "$name 顶点数 $vertexCount 超过 USHORT 上限，已截断到 65535")
        }
        val maxQuads = minOf(quads.count, 65535 / 4)
        val usedVertices = maxQuads * 4
        val usedIndices = maxQuads * 6
        val descriptor = RawMeshDescriptorBuilder().use { builder ->
            builder
                .streamLayout(RawMeshStreamLayout(bufferSlot = 0, baseOffset = 0, stride = 24))
                .streamAttribute(
                    RawMeshStreamAttribute(
                        attribute = MeshVertexAttribute.POSITION,
                        valueType = MeshVertexAttributeType.FLOAT3,
                        isNormalized = false,
                        recordByteOffset = 0,
                        streamLayoutIndex = 0,
                    ),
                )
                .streamAttribute(
                    RawMeshStreamAttribute(
                        attribute = MeshVertexAttribute.UV0,
                        valueType = MeshVertexAttributeType.FLOAT2,
                        isNormalized = false,
                        recordByteOffset = 12,
                        streamLayoutIndex = 0,
                    ),
                )
                .streamAttribute(
                    RawMeshStreamAttribute(
                        attribute = MeshVertexAttribute.COLOR,
                        valueType = MeshVertexAttributeType.UBYTE4,
                        isNormalized = true,
                        recordByteOffset = 20,
                        streamLayoutIndex = 0,
                    ),
                )
                .vertexCount(usedVertices)
                .indexCount(usedIndices)
                .indexType(MeshIndexSizeType.UNSIGNED_SHORT)
                .isDynamic(false)
                .boundingBox(
                    BoundingBox(
                        center = Vector3(0f, 0f, 0f),
                        halfExtent = Vector3(SKY_RADIUS, SKY_RADIUS, SKY_RADIUS),
                    ),
                )
                .addSubMesh(0, usedIndices, 0, name, PrimitiveType.TRIANGLES)
                .build()
        }
        return descriptor.use { desc ->
            RawMesh.create(desc).use { raw ->
                check(raw.isValid()) { "$name RawMesh 无效" }
                check(raw.populateVertexBuffer(0) { buffer ->
                    var offset = 0
                    for (i in 0 until usedVertices) {
                        buffer.putFloat(offset, quads.positions[i * 3])
                        buffer.putFloat(offset + 4, quads.positions[i * 3 + 1])
                        buffer.putFloat(offset + 8, quads.positions[i * 3 + 2])
                        buffer.putFloat(offset + 12, quads.uvs[i * 2])
                        buffer.putFloat(offset + 16, quads.uvs[i * 2 + 1])
                        buffer.put(offset + 20, quads.colors[i * 4])
                        buffer.put(offset + 21, quads.colors[i * 4 + 1])
                        buffer.put(offset + 22, quads.colors[i * 4 + 2])
                        buffer.put(offset + 23, quads.colors[i * 4 + 3])
                        offset += 24
                    }
                    true
                }) { "$name 顶点写入失败" }
                check(raw.populateIndicesBuffer { buffer ->
                    var offset = 0
                    for (i in 0 until usedIndices) {
                        buffer.putShort(offset, quads.indices[i])
                        offset += 2
                    }
                    true
                }) { "$name 索引写入失败" }
                MeshResource.createWithRawMesh(raw, name)
            }
        }
    }

    private fun starTint(bv: Double): Triple<Double, Double, Double> {
        val v = bv.coerceIn(-0.35, 2.0)
        return when {
            v < 0.05 -> Triple(0.72, 0.84, 1.00)  // O/B 蓝白
            v < 0.45 -> Triple(0.88, 0.94, 1.00)  // A 白
            v < 0.85 -> Triple(1.00, 0.98, 0.94)  // F/G 微暖白
            v < 1.35 -> Triple(1.00, 0.90, 0.78)  // K 橙
            else -> Triple(1.00, 0.78, 0.62)      // M 红橙
        }
    }

    /** 星点贴图：中心白、边缘黑的径向衰减；加色混合下自然变成圆形光点。 */
    fun starSprite(): TextureResource {
        val size = STAR_SPRITE
        val pixels = IntArray(size * size)
        val c = (size - 1) / 2f
        for (y in 0 until size) {
            for (x in 0 until size) {
                val dx = (x - c) / c
                val dy = (y - c) / c
                val r = kotlin.math.sqrt(dx * dx + dy * dy)
                var i = exp(-(r / 0.46).toDouble().let { it * it }).toFloat()
                i += 0.55f * exp(-(r / 0.16).toDouble().let { it * it }).toFloat()
                i = i.coerceIn(0f, 1f)
                val v = (i * 255).toInt().coerceIn(0, 255)
                pixels[y * size + x] = (0xFF shl 24) or (v shl 16) or (v shl 8) or v
            }
        }
        val bmp = Bitmap.createBitmap(size, size, Bitmap.Config.ARGB_8888)
        bmp.setPixels(pixels, 0, size, 0, 0, size, size)
        return TextureResource.create(
            bmp,
            TextureCreateOption().apply { mipmapMode = TextureMipmapMode.NONE },
        )
    }

    /** 银河云团贴图：更柔和、略带不规则边缘的白色光斑。 */
    fun cloudSprite(): TextureResource {
        val size = MW_SPRITE
        val pixels = IntArray(size * size)
        val c = (size - 1) / 2f
        for (y in 0 until size) {
            for (x in 0 until size) {
                val dx = (x - c) / c
                val dy = (y - c) / c
                val r = kotlin.math.sqrt(dx * dx + dy * dy)
                val angle = kotlin.math.atan2(dy, dx)
                val lobes = 0.88f + 0.12f * sin(angle * 3f + 0.7f).toFloat()
                var i = exp(-(r / 0.50).toDouble().let { it * it }).toFloat() * lobes
                i += 0.12f * exp(-(r / 0.20).toDouble().let { it * it }).toFloat()
                i = i.coerceIn(0f, 1f) * (1f - r.coerceIn(0f, 1f) * 0.25f)
                val v = (i * 255).toInt().coerceIn(0, 255)
                pixels[y * size + x] = (0xFF shl 24) or (v shl 16) or (v shl 8) or v
            }
        }
        val bmp = Bitmap.createBitmap(size, size, Bitmap.Config.ARGB_8888)
        bmp.setPixels(pixels, 0, size, 0, 0, size, size)
        return TextureResource.create(
            bmp,
            TextureCreateOption().apply { mipmapMode = TextureMipmapMode.NONE },
        )
    }
}
