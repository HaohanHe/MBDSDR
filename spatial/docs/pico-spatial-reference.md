# PICO Spatial 6.2.8 接入摘要

本文记录本工程实际使用的 API 边界。2026-12-06 已从 PICO Maven 仓库取得 `sense:6.2.8`（AAR SHA-256 `0301c5a52ec12e78b558ef292cb0db0b13d6cb77c0d4fc0b7ccb017f97c1f45d`），并用 `javap` 与 Kotlin 编译核实生产桥接签名；不再使用按方法名猜测参数的反射适配。编译通过不等于真机锚点服务已验收。

## 持久空间锚点（Sense）

- 依赖：`com.pico.spatial.sense:sense:6.2.8`。
- 入口类：`com.pico.spatial.sense.world.WorldTrackingManager`。
- 本工程封装的四个操作：`createAnchor(Vector3, EulerAngles, String)`、`loadAnchor(Array<UUID>)`、`removeAnchor(UUID)`、`subscribeAnchorUpdate(AnchorUpdateSubscriber<WorldAnchor>)`。前三者为挂起函数并返回 `WorldTrackingResult`；订阅返回 `Cancellable`。
- `loadAnchor` 必须唯一返回所请求 UUID；`WorldTrackingResult.Error` 保留错误码与消息。删除可直接按 UUID 请求，不要求先前加载成功；只有 SDK 成功后才关闭订阅、清除内存句柄与 UUID，失败保留状态以便重试。
- 数据是服务端签发的锚点 UUID 与 Stage 坐标系位姿；UUID 不是设备坐标，也不应跨设备假定可恢复。
- `AnchorEntity(camera)` 只是相机跟随实体，不是持久世界锚点。
- 创建/加载只在 SDK 明确成功后落盘；加载失败不自动重建，订阅尚无位姿时显示“等待位姿”，不以普通 Entity 冒充定位成功。SDK 创建成功但本地保存失败时，UUID 与句柄仍保留在当前进程，`persistenceWarning` 明确提示“未持久化、勿重复创建”；这不等于重启后仍可恢复。
- 位姿进入 ECS 前使用场景根的 `convertPositionFrom` / `convertRotationFrom`，与手部 Stage→ECS 换算同源。

Manifest：

```xml
<uses-permission android:name="com.picovr.permission.SPATIAL_ANCHOR" />
```

权限与系统空间锚点服务可用性是两件事；系统拒绝、服务缺失、runtime 过旧都作为失败展示。持久 UUID 存应用私有 SharedPreferences，清除应用数据会失去恢复索引，但不会删除服务端锚点；需要重建时应先成功调用 `removeAnchor`。已保存字符串损坏时停止自动创建并保留原值，不把它误判为“从未保存”而覆盖恢复线索；目前没有自动清除或重置入口。

官方链接：

- 空间锚点教程：https://developer-cn.picoxr.com/document/spatial-sdk/spatial-anchor/
- WorldTrackingManager API：https://developer-cn.picoxr.com/spatial-api/6.2.8/sensepack/sense/com.pico.spatial.sense.world/-world-tracking-manager/index.html

## HMD / Controller 追踪

- Provider：`HMDTrackingProvider`、`ControllerTrackingProvider`；通过 `DataProvider.DataListener` 接收数据。
- 生命周期：`start()` 返回 `StartResult.SUCCESS/PENDING`；`stop()` 停止。`SupportState` 必须原样反映支持/权限/Full Space 状态。每个本地回调与注册到 provider 的 `DataListener` 按对象身份一一对应，`removeListener/removePairListener` 必须反注册同一实例，避免反复前后台切换累积回调。
- HMD 数据含 `hmdPose(position, rotation)`；Controller 数据含左右 `ControllerPose`。内部时间戳不作为本工程新鲜度依据，采用收到帧时的 `SystemClock.elapsedRealtime()`。
- 首帧未到时 `RUNNING` 只表示启动请求被接受，不表示已有 pose；转换失败或帧超过 1 秒标“无新鲜 pose”。
- 退到后台停止并清空旧 pose，回前台重新启动；不以旧帧充当实时追踪。

Manifest 不额外声明 HMD/Controller 位姿权限；具体设备的系统追踪授权与 Full Space 限制仍需运行时检查。手部追踪仍单独声明并运行时申请 `com.picovr.permission.HAND_TRACKING`。

官方链接：

- HMD：https://developer-cn.picoxr.com/document/spatial-sdk/hmd-tracking/
- Controller：https://developer-cn.picoxr.com/document/spatial-sdk/controller-tracking/
- 手部：https://developer-cn.picoxr.com/document/spatial-sdk/hand-tracking/

## Stage 与场景样式

`SpatialView` 的 ECS 局部空间与 `DataProvider` 的 Stage 空间不能混用。本工程使用 `Entity.convertPositionFrom(stagePosition, null)` 与 `Entity.convertRotationFrom(stageRotation, null)`。Stage style 打开后不能热改，Mixed/Full 切换需关闭再打开。

官方链接：
https://developer-cn.picoxr.com/document/spatial-sdk/spatialml-scenario-tutorial-style-camera/

## 模拟器与真机边界

- 官方要求设备 runtime 不低于 SDK；6.2.8 应用不能以 6.2.1 runtime 作为验收目标。
- 模拟器可验证进程、Manifest、HTTP 与降级状态，不能证明真实空间定位、锚点持久化、HMD/Controller 追踪质量或传感器权限行为。
- Windows 官方最低 GPU 要求为 NVIDIA GTX 1060；低于门槛或图形后端崩溃不是应用锚点失败的证据。
- 真机待验：锚点创建/跨进程恢复/移除与 UUID 持久化、权限拒绝文案、Stage→ECS 方向与位置、HMD/双手柄启停与后台恢复、AnchorEntity 世界面板可读性。
- 命令通道可在普通 JVM/回环服务器验证，但电脑到头显的局域网路由、token 失效、ACK 重投必须在目标网络与真机复验。
