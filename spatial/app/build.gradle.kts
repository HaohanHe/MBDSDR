plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.kotlin.android)
    alias(libs.plugins.compose.compiler)
}

android {
    namespace = "com.mbdsdr.spatial"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.mbdsdr.planetarium" // VibeLab 包名唯一：原 com.mbdsdr.spatial 已被占用；namespace/Kotlin 包名保持不动
        // Spatial SDK 自身只要求 minSdk 24；PICO OS 6 的基线是 Android 14（API 34）。
        // 之前写 35 会让 API 34 的设备直接装不上（INSTALL_FAILED_OLDER_SDK），
        // 而本应用没有任何 Android 15 专属 API，没有必要把门槛抬高。
        minSdk = 34
        targetSdk = 35
        versionCode = 2
        versionName = "1.0.1" // 作品版本（与 VibeLab version.name 一致）；不再借用 Spatial BOM 版本号

        vectorDrawables { useSupportLibrary = true }
        // x86_64 仅用于模拟器联调（PICO 真机走 arm64-v8a），两者打包进同一 debug APK。
        ndk {
            abiFilters.add("arm64-v8a")
            abiFilters.add("x86_64")
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = true
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro"
            )
            // 没有独立 release 签名材料时回退 debug 签名，与 mobile 端一致：
            // 否则 assembleRelease 只能产出 *-unsigned.apk，真机 adb install
            // 会直接 INSTALL_PARSE_FAILED_NO_CERTIFICATES。侧载/比赛演示可用，
            // 正式分发仍应另配正式 keystore。
            signingConfig = signingConfigs.getByName("debug")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_11
        targetCompatibility = JavaVersion.VERSION_11
    }

    kotlinOptions { jvmTarget = "11" }

    buildFeatures { compose = true }
    androidResources {
        // Spatial SDK 的模型加载器含 `Entity.load(AssetFileDescriptor)` 内存映射
        // 路径（字节码已核对：用 getDeclaredLength/getStartOffset 建 MappedByteBuffer，
        // 长度未知直接报错），而 Android 对压缩资产不能 openFd。把 .glb 原样存入
        // APK，流式与 fd/mmap 两种加载路径都成立；代价约 1.2 MB。
        noCompress.add("glb")
    }
    // 单测没有 Robolectric：android.os.SystemClock 返回默认值 0，
    // 契约测试按仓库根目录解析 docs/gradle 文件。
    testOptions {
        unitTests.isReturnDefaultValues = true
        unitTests.all { it.workingDir = rootProject.projectDir }
    }

    sourceSets["main"].assets.srcDir(rootProject.file("../mobile/assets/sky"))
}

dependencies {
    implementation(libs.androidx.core.ktx)
    implementation(platform(libs.spatial.bom))
    implementation(libs.spatial.core)
    implementation(libs.spatial.ui.platform)
    implementation(libs.spatial.ui.foundation)
    implementation(libs.spatial.ui.design)
    implementation(libs.spatial.tracking)
    implementation(libs.spatial.sense)
    implementation("com.google.code.gson:gson:2.11.0")
    implementation("androidx.activity:activity-compose:1.10.1")
    // GNSS 直插：CH340/CP2102/FTDI 等 USB 串口驱动（MIT，JitPack）。
    implementation(libs.usb.serial)
    testImplementation("junit:junit:4.13.2")
}

configurations.all {
    resolutionStrategy {
        exclude("androidx.compose.ui", "ui")
        exclude("androidx.compose.ui", "ui-graphics")
        exclude("androidx.compose.ui", "ui-text")
        exclude("androidx.compose.foundation", "foundation")
    }
}
