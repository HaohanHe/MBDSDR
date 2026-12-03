# Gson 通过反射按字段名读写 JSON。R8 默认会重命名字段，
# 而模型里很多字段没有 @SerializedName（schema、kind、utc、samples、mag…），
# 一旦被改名，release 包解析内置观测包时会直接 NPE（已实测：Bundle.kt:155）。
# 因此这些包里的字段名必须保留；类名仍可混淆，Gson 通过 Class 对象访问不受影响。
-keepattributes Signature, *Annotation*

-keepclassmembers class com.mbdsdr.spatial.data.** { <fields>; }
-keepclassmembers class com.mbdsdr.spatial.task.** { <fields>; }
-keepclassmembers class com.mbdsdr.spatial.sdr.** { <fields>; }
-keepclassmembers class com.mbdsdr.spatial.net.** { <fields>; }
-keepclassmembers class com.mbdsdr.spatial.pointing.** { <fields>; }

# Gson 内部依赖泛型签名与注解；避免 R8 把 TypeToken 的泛型信息裁掉。
-keep class com.google.gson.reflect.TypeToken { *; }
-keep class * extends com.google.gson.reflect.TypeToken
